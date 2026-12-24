"""The desktop window, offscreen: loading, the BOM, placing, undo, search, units, notes."""
from __future__ import annotations

import json
import unittest
from unittest import mock

import support
from fixtures import board_bytes, write_board, write_project
from pcb_model import SEARCH_HIGHLIGHT_COLOR, SELECT_HIGHLIGHT_COLOR
from qt_support import QtTest

if support.HAS_QT:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    import main

    CTRL = Qt.KeyboardModifier.ControlModifier
    SHIFT = Qt.KeyboardModifier.ShiftModifier
    KEY = Qt.Key


class Loading(QtTest):
    def test_start(self):
        window = self.window()
        self.assertEqual(self.message(window), "Ready. Open a .PcbDoc file.")
        window._on_place_row()
        window._undo_toggle()
        window._fit_view()

    def test_board_with_its_project_and_progress(self):
        write_project(self.dir)
        self.board.with_suffix(".popstate.json").write_text('{"placed": ["R2"]}')
        window = self.loaded_window()
        self.assertEqual(window._combo_variant.currentText(), "Low cost")
        self.assertEqual(window._placement.placed, {"R2"})
        self.assertIn("4k7", self.names(window))
        self.assertIn("auto-loaded DNP (Low cost) from project.PrjPcb", self.message(window))
        self.assertFalse(window._banner.isVisible())

    def test_variants_do_not_outlive_their_board(self):
        write_project(self.dir)
        window = self.loaded_window()
        other = self.dir / "other"
        other.mkdir()
        self.open(window, write_board(other))
        self.assertEqual(list(window._variants), ["[No Variations]"])
        self.assertEqual((window._dnp, window._combo_variant.count()), (frozenset(), 1))

    def test_a_board_that_can_not_be_read(self):
        window = self.loaded_window()
        bad = self.dir / "bad.PcbDoc"
        bad.write_bytes(b"x")
        self.open(window, bad)
        self.assertEqual(self.errors, ["Load Error"])
        self.assertEqual(window._model.board_name, "board.PcbDoc")
        self.assertTrue(window._btn_open.isEnabled())

    def test_close_during_a_load(self):
        """It used to crash: the thread was destroyed while running."""
        window = self.window()
        self.loader.gate.clear()
        window._load_file(self.board)
        worker = window._worker
        self.wait_for(worker.isRunning, "the thread")
        QApplication.instance().processEvents()
        # close() waits for the thread, so something else has to let it go on
        with mock.patch.object(worker, "wait", side_effect=lambda: (self.loader.gate.set(),
                                                                    type(worker).wait(worker))):
            self.assertTrue(window.close())
        self.assertFalse(worker.isRunning())
        self.process()
        self.assertIsNone(window._model)  # the result came too late to be shown

    def test_no_close_with_unsaved_progress_during_a_load(self):
        window = self.loaded_window()
        window._placement.toggle("R1")
        self.loader.gate.clear()
        window._load_file(self.board)  # Discard
        self.assertFalse(window.close())
        self.assertIn("still loading", self.message(window))
        self.loader.gate.set()
        self.loaded(window)

    def test_one_load_at_a_time(self):
        window = self.window()
        self.loader.gate.clear()
        window._load_file(self.board)
        window._load_file(self.board)
        self.assertEqual(self.message(window), "Another board is still loading.")
        self.loader.gate.set()
        self.loaded(window)
        self.assertEqual(len(self.loader.loaded), 1)

    def test_unsaved_progress_is_asked_about(self):
        window = self.loaded_window()
        window._placement.toggle("R1")
        self.answer = main.QMessageBox.StandardButton.Cancel
        window._load_file(self.board)
        self.assertEqual((self.asked, window._worker), (["Unsaved Progress"], None))
        self.assertFalse(window.close())

    def test_the_board_has_changed(self):
        window = self.loaded_window()
        window._btn_auto_save.setChecked(True)
        window._select_row(self.row(window, "MCU"))
        window._on_place_row()
        self.board.write_bytes(board_bytes(note="revised"))
        self.open(window)
        self.assertTrue(window._banner.isVisible() and window._btn_start_fresh.isVisible())
        self.assertIn("has changed since", window._lbl_banner.text())
        window._btn_start_fresh.click()
        self.assertEqual(window._placement.placed, frozenset())
        self.assertFalse(window._banner.isVisible())
        self.assertTrue((self.dir / "board.popstate.bak.json").exists())


class Rows(QtTest):
    def setUp(self):
        super().setUp()
        self.w = self.loaded_window()

    def click_row(self, row: int) -> None:
        table = self.w._bom_table
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                         table.visualItemRect(table.item(row, 1)).center())
        self.process()

    def test_a_row_highlights_its_parts(self):
        self.click_row(4)
        self.assertEqual(self.highlighted(self.w), ({"R1", "R2"}, SELECT_HIGHLIGHT_COLOR))
        self.assertEqual(self.w._lbl_step.text(), "Step 5 of 8")

    def test_the_same_row_again_after_clearing_the_selection(self):
        """Nothing used to happen."""
        for clear in (self.w._on_clear_selection,
                      lambda: (self.w._btn_dnp_view.click(), self.w._btn_dnp_view.click())):
            self.click_row(4)
            clear()
            self.assertEqual(self.highlighted(self.w)[0], set())
            self.click_row(4)
            self.assertEqual((self.w._current_index, self.highlighted(self.w)[0]), (4, {"R1", "R2"}))

    def test_stepping_skips_hidden_rows(self):
        self.search(self.w, "r")  # not the capacitors' or headers' rows
        shown = [r for r in range(8) if not self.w._bom_table.isRowHidden(r)]
        self.assertTrue(0 < len(shown) < 8)
        self.w._select_row(shown[0])
        self.w.setFocus()
        for row in shown[1:]:
            self.key(self.w, KEY.Key_Down)
            self.assertEqual(self.w._current_index, row)
        self.assertFalse(self.w._btn_next.isEnabled())
        self.key(self.w, KEY.Key_Up)
        self.assertEqual(self.w._current_index, shown[-2])

    def test_arrows_on_the_board_step_the_bom(self):
        self.w._select_row(0)
        self.key(self.w, KEY.Key_Down, widget=self.w._viewers["TOP"])
        self.assertEqual(self.w._current_index, 1)

    def test_place_row_and_next(self):
        self.w._select_row(4)
        self.w.setFocus()
        self.key(self.w, KEY.Key_Space)
        self.assertEqual(self.w._placement.placed, {"R1", "R2"})  # R4 is on the bottom
        self.assertEqual(self.w._current_index, 5)
        self.assertIn("next: 1k", self.message(self.w))
        self.assertEqual(self.w._lbl_progress.text(), "Fitted 2/14 (14.3%)")
        self.assertEqual([self.w._bom_table.item(4, c).text() for c in (1, 2, 3)], ["3", "2", "1"])

    def test_space_does_not_press_the_focused_button(self):
        self.w._select_row(4)
        self.key(self.w, KEY.Key_Space, widget=self.w._btn_silkscreen)
        self.assertFalse(self.w._btn_silkscreen.isChecked())
        self.assertEqual(self.w._current_index, 5)

    def test_next_unplaced(self):
        self.w._placement.set_placed(["C1", "C2", "C10"], True)
        self.w.setFocus()
        self.key(self.w, KEY.Key_N)
        self.assertEqual(self.w._current_index, 1)
        self.key(self.w, KEY.Key_N, SHIFT)
        self.assertIn("No more unplaced rows above", self.message(self.w))

    def test_undo_takes_back_a_whole_row(self):
        self.w._select_row(4)
        self.w._on_place_row()
        self.click_part(self.w, "R3", double=True)
        self.assertEqual(self.w._placement.placed, {"R1", "R2", "R3"})
        self.w._undo_toggle()
        self.assertEqual(self.w._placement.placed, {"R1", "R2"})
        self.w._undo_toggle()
        self.assertEqual((self.w._placement.placed, self.w._current_index), (set(), 4))
        self.w._undo_toggle()
        self.w._redo_toggle()
        self.assertEqual((self.w._placement.placed, self.w._current_index), ({"R1", "R2"}, 5))

    def test_hide_fitted(self):
        self.w._btn_hide_fitted.setChecked(True)
        self.w._select_row(5)
        self.w._on_place_row()
        self.assertNotIn("1k", self.names(self.w))
        self.w._undo_toggle()
        self.assertIn("1k", self.names(self.w))

    def test_columns_and_order(self):
        """Every row number refers to the order shown, whatever it is."""
        w = self.w
        w._select_row(4)
        w._combo_order.setCurrentIndex(w._combo_order.findData("name"))
        self.assertEqual(self.names(w)[:3], ["1k", "10k", "100n"])
        self.assertEqual(w._current_index, 1)  # still on 10k
        self.assertEqual(w._row_index_of("R3"), 0)
        w._on_place_row()
        self.assertEqual(w._placement.placed, {"R1", "R2"})
        w._on_header_clicked(1)
        self.assertEqual(self.names(w)[0], "100n")
        self.click_part(w, "U1")
        self.assertIn(f"(row {self.row(w, 'MCU') + 1})", self.message(w))

    def test_remaining_order_only_moves_rows_when_asked(self):
        w = self.w
        w._combo_order.setCurrentIndex(w._combo_order.findData("remaining"))
        self.assertEqual(self.names(w)[0], "100n")
        w._select_row(0)
        w._on_place_row()
        self.assertEqual(self.names(w)[0], "100n")
        w._btn_resort.click()
        self.assertNotEqual(self.names(w)[0], "100n")


class Shortcuts(QtTest):
    """Undo, redo and Ctrl+0 work wherever the focus is, but in text it is the text's undo."""

    def setUp(self):
        super().setUp()
        self.w = self.loaded_window()
        self.w._placement.add_unit()
        self.w._update_progress()
        self.w._select_row(5)
        self.w._on_place_row()

    def test_undo_and_redo_from_every_widget(self):
        w = self.w
        for widget in (w._combo_unit, w._combo_order, w._bom_table, w._viewers["TOP"], w,
                       w._btn_labels):
            with self.subTest(type(widget).__name__):
                self.assertEqual(w._placement.placed, {"R3"})
                self.key(w, KEY.Key_Z, CTRL, widget)
                self.assertEqual(w._placement.placed, set())
                self.key(w, KEY.Key_Y, CTRL, widget)
                self.assertEqual(w._placement.placed, {"R3"})
                self.key(w, KEY.Key_Z, CTRL, widget)
                self.key(w, KEY.Key_Z, CTRL | SHIFT, widget)

    def test_the_filter_box_undoes_its_own_text(self):
        box = self.w._search_box
        box.setFocus()
        QTest.keyClicks(box, "10k n")
        self.key(self.w, KEY.Key_Z, CTRL)
        self.assertEqual((box.text(), self.w._placement.placed), ("", {"R3"}))
        self.key(self.w, KEY.Key_Y, CTRL)
        self.assertEqual((box.text(), self.w._placement.placed), ("10k n", {"R3"}))
        self.key(self.w, KEY.Key_Z, CTRL)
        self.key(self.w, KEY.Key_Z, CTRL)  # nothing left to undo: still not the placement
        self.assertEqual(self.w._placement.placed, {"R3"})

    def test_fit_view(self):
        w = self.w
        viewer = w._viewers["TOP"]
        fitted = self.zoom(viewer)
        for widget in (viewer, w._bom_table, w._combo_unit, w._search_box, w):
            with self.subTest(type(widget).__name__):
                w._select_row(5)
                w._zoom_to_selection()
                self.assertGreater(self.zoom(viewer), fitted * 1.5)
                self.key(w, KEY.Key_0, CTRL, widget)
                self.assertAlmostEqual(self.zoom(viewer), fitted, places=6)
        self.assertEqual(w._search_box.text(), "")

    def test_fit_view_fits_both_panes(self):
        w = self.w
        w._btn_both_view.click()
        self.process()
        w._select_row(0)
        w._zoom_to_selection()
        self.assertFalse(any(v._fitted for v in w._viewers.values()))
        self.key(w, KEY.Key_0, CTRL, w._viewers["BOTTOM"])
        self.assertTrue(all(v._fitted for v in w._viewers.values()))

    def test_zero_can_be_typed(self):
        box = self.w._search_box
        box.setFocus()
        QTest.keyClicks(box, "0 n")
        self.assertEqual(box.text(), "0 n")

    def test_the_boxes_still_find_their_items(self):
        self.key(self.w, KEY.Key_Q, widget=self.w._combo_order)
        self.assertEqual(self.w._combo_order.currentData(), "quantity")


class Board(QtTest):
    def setUp(self):
        super().setUp()
        self.w = self.loaded_window()
        self.viewer = self.w._viewers["TOP"]

    def test_double_click_places_a_part(self):
        self.click_part(self.w, "R1", double=True)
        self.assertEqual(self.w._placement.placed, {"R1"})
        self.w._select_row(0)
        self.click_part(self.w, "R1", double=True)  # not in the selected row
        self.assertEqual(self.w._placement.placed, {"R1"})

    def test_resizing_keeps_the_zoom(self):
        """It used to go back to the whole board."""
        self.w._select_row(5)
        self.w._zoom_to_selection()
        before = self.zoom(self.viewer)
        size = self.viewer.size()
        self.w.resize(self.w.width() - 150, self.w.height() - 60)
        self.process()
        self.assertNotEqual(self.viewer.size(), size)
        self.assertAlmostEqual(self.zoom(self.viewer), before, places=6)
        self.w._fit_view()
        fitted = self.zoom(self.viewer)
        self.w.resize(self.w.width() - 300, self.w.height())
        self.process()
        self.assertLess(self.zoom(self.viewer), fitted)  # a fitted board stays fitted

    def test_a_change_of_placement_keeps_the_zoom(self):
        self.w._select_row(5)
        self.w._zoom_to_selection()
        before = self.viewer.viewportTransform()
        self.w._placement.toggle("R3")
        self.w._update_viewer()
        self.w._btn_silkscreen.click()
        self.assertEqual(self.viewer.viewportTransform(), before)

    def test_details_card(self):
        card = self.w._details
        self.click_part(self.w, "U1")
        fields = dict(card.part.fields)
        self.assertTrue(card.isVisible())
        self.assertEqual((fields["Name"], fields["Part No."], fields["Side"], fields["Status"],
                          fields["BOM row"]),
                         ("MCU", "MCU-32", "Top", "Not placed", "7 (quantity 1)"))
        self.click_part(self.w, "U1", double=True)  # which the card must not be in the way of
        self.assertEqual(dict(card.part.fields)["Status"], "Placed")
        self.key(self.w, KEY.Key_Escape)
        self.assertFalse(card.isVisible())
        self.click_part(self.w, "D1")
        fields = dict(card.part.fields)
        self.assertEqual((fields["Name"], fields["Part No."]), ("LED green 0603", ""))

    def test_card_of_a_part_that_is_not_in_the_bom(self):
        self.click_part(self.w, "MH1")
        self.assertEqual(dict(self.w._details.part.fields)["BOM row"], "Not in the BOM")

    def test_sides(self):
        self.w._btn_bottom_view.click()
        self.w._select_row(0)
        self.assertEqual(self.highlighted(self.w, "BOTTOM")[0], {"C3"})
        self.w._on_place_row()
        self.assertEqual(self.w._placement.placed, {"C3"})
        self.click_part(self.w, "R4", "BOTTOM")
        self.assertEqual(dict(self.w._details.part.fields)["Side"], "Bottom")

    def test_both_sides(self):
        w = self.w
        w._btn_both_view.click()
        self.process()
        self.assertTrue(all(v.isVisible() for v in w._viewers.values()))
        w._select_row(0)
        self.assertEqual((self.highlighted(w)[0], self.highlighted(w, "BOTTOM")[0]),
                         ({"C1", "C2", "C10"}, {"C3"}))
        w._on_place_row()
        self.assertEqual(w._placement.placed, {"C1", "C2", "C3", "C10"})
        self.assertNotIn("on this side", self.message(w))
        w._on_clear_selection()
        self.click_part(w, "U2", "BOTTOM", double=True)
        self.assertIn("U2", w._placement.placed)
        self.assertIs(w._details.parent(), w._viewers["BOTTOM"])
        w._btn_top_view.click()
        self.assertFalse(w._viewers["BOTTOM"].isVisible())
        self.assertIs(w._details.parent(), w._viewers["TOP"])

    def test_zoom_to_a_selection_on_one_side(self):
        w = self.w
        w._btn_both_view.click()
        self.process()
        w._select_row(5)  # only on the top
        w._zoom_to_selection()
        self.assertEqual([w._viewers[s]._fitted for s in ("TOP", "BOTTOM")], [False, True])

    def test_it_draws(self):
        self.w._select_row(4)
        self.process()
        image = self.viewer.viewport().grab().toImage()
        x0, y0, x1, _y1 = self.w._model.component_bounds["R1"]
        # The second pad: the first has the stripes of pin 1
        at = self.viewer.viewport().mapFrom(self.viewer, QPoint(self.viewer.item_to_view(
            x0 + 3.5 + 1, y0 + 1 + 1)))
        ratio = image.devicePixelRatio()
        self.assertEqual(image.pixelColor(int(at.x() * ratio), int(at.y() * ratio)).name().upper(),
                         SELECT_HIGHLIGHT_COLOR)


class Search(QtTest):
    def setUp(self):
        super().setUp()
        self.w = self.loaded_window()

    def test_matches_are_highlighted(self):
        self.search(self.w, "10k")
        self.assertEqual(self.names(self.w), ["10k"])
        self.assertEqual(self.highlighted(self.w), ({"R1", "R2"}, SEARCH_HIGHLIGHT_COLOR))
        self.assertEqual(self.message(self.w), "Search: 1 row, 3 parts (2 on this side)")
        self.w._select_row(4)
        self.assertEqual(self.highlighted(self.w)[1], SELECT_HIGHLIGHT_COLOR)
        self.w._on_clear_selection()
        self.search(self.w, "")
        self.assertEqual((len(self.names(self.w)), self.highlighted(self.w)[0]), (8, set()))
        self.search(self.w, "nothing like this")
        self.assertEqual((self.names(self.w), self.message(self.w)),
                         ([], "Search: no matching rows"))

    def test_scope(self):
        self.search(self.w, "MCU-32")
        self.assertEqual(self.names(self.w), ["MCU"])
        self.w._btn_search_sn.click()
        self.assertEqual(self.names(self.w), [])
        self.search(self.w, "R3")
        self.assertEqual(self.names(self.w), ["1k"])
        self.w._btn_search_refs.click()
        self.assertEqual(self.names(self.w), [])

    def test_parts_without_a_comment_are_found_by_description(self):
        self.search(self.w, "led green")
        self.assertEqual(self.names(self.w), ["LED green 0603"])

    def test_stepping_does_not_wait_for_the_search(self):
        self.w._search_box.setText("LDO")
        self.w._on_next()
        self.assertEqual(self.w._active_bom[self.w._current_index][0].comment, "LDO")

    def test_it_stays_for_the_next_board(self):
        self.search(self.w, "10k")
        self.open(self.w)
        self.assertEqual(self.highlighted(self.w)[0], {"R1", "R2"})


class Find(QtTest):
    """Enter in the filter box finds the part with the designator in it."""

    def setUp(self):
        super().setUp()
        write_project(self.dir, current="Full")
        self.w = self.loaded_window()

    def find(self, text: str) -> None:
        self.w._search_box.setFocus()
        self.w._search_box.selectAll()
        QTest.keyClicks(self.w._search_box, text)
        self.key(self.w, KEY.Key_Return)

    def view(self) -> str:
        return self.w._view_side

    def card(self) -> dict[str, str]:
        return dict(self.w._details.part.fields)

    def shown_around(self, viewer, designator: str) -> bool:
        """Whether the view is zoomed in on a part, with some room around it."""
        x0, y0, x1, y1 = self.w._model.component_bounds[designator]
        vx, vy = self.w._model.viewbox_origin
        area = viewer.viewport().geometry()
        corners = [viewer.item_to_view(x - vx, y - vy) for x in (x0 - 3, x1 + 3)
                   for y in (y0 - 3, y1 + 3)]
        return not viewer._fitted and all(area.contains(corner) for corner in corners)

    def test_only_that_part_is_highlighted(self):
        w = self.w
        w._select_row(0)
        w._btn_auto_zoom.setChecked(False)
        self.find("  r1 ")
        self.assertEqual(self.highlighted(w), ({"R1"}, SEARCH_HIGHLIGHT_COLOR))
        self.assertIn(">R1</text>", w._viewers["TOP"]._markers_svg)
        self.assertTrue(self.shown_around(w._viewers["TOP"], "R1"))
        self.assertEqual((w._current_index, w._bom_table.selectedItems()), (-1, []))
        self.assertEqual(self.names(w), ["10k"])
        self.assertEqual(w._bom_table.item(4, 0).background().color().name(), "#ffc800")  # flash
        self.assertEqual(self.message(w), "R1 — top side — 10k")
        self.assertTrue(w._details.isVisible())
        self.assertEqual((w._details.part.designator, self.card()["Side"]), ("R1", "Top"))
        self.assertEqual(w._search_box.selectedText(), w._search_box.text())
        self.assertIs(QApplication.focusWidget(), w._search_box)
        self.assertFalse(w._btn_auto_zoom.isChecked())
        w._btn_labels.click()
        self.assertNotIn(">R1</text>", w._viewers["TOP"]._markers_svg)

    def test_the_search_may_still_be_waiting(self):
        self.w._search_box.setText("U1")
        self.key(self.w, KEY.Key_Enter, widget=self.w._search_box)
        self.assertFalse(self.w._filter_timer.isActive())
        self.assertEqual((self.names(self.w), self.message(self.w)),
                         (["MCU"], "U1 — top side — MCU"))

    def test_other_text_only_filters(self):
        w = self.w
        w._select_row(0)
        for text in ("10k", "R", "R1 R2", " ", "nothing like this"):
            with self.subTest(text):
                self.find(text)
                self.wait_for(lambda: not w._filter_timer.isActive(), "the search")
                self.assertEqual((w._found, w._current_index, w._details.part), (None, 0, None))
        w._on_clear_selection()
        self.find("10k")
        self.wait_for(lambda: not w._filter_timer.isActive(), "the search")
        self.assertEqual(self.message(w), "Search: 1 row, 3 parts (2 on this side)")
        self.assertEqual(self.errors, [])

    def test_without_a_board(self):
        window = self.window()
        window._search_box.setText("R1")
        self.key(window, KEY.Key_Return, widget=window._search_box)
        self.assertIsNone(window._found)

    def test_it_switches_to_the_side_of_the_part(self):
        w = self.w
        self.find("r4")
        self.assertEqual((self.view(), w._btn_bottom_view.isChecked()), ("BOTTOM", True))
        self.assertEqual(self.highlighted(w, "BOTTOM"), ({"R4"}, SEARCH_HIGHLIGHT_COLOR))
        self.assertTrue(self.shown_around(w._viewers["BOTTOM"], "R4"))
        self.assertIs(w._details.parent(), w._viewers["BOTTOM"])
        self.assertEqual(self.message(w), "R4 — bottom side — 10k")
        self.find("R1")
        self.assertEqual((self.view(), w._btn_top_view.isChecked()), ("TOP", True))
        w._btn_bottom_view.click()
        self.assertEqual((w._found, self.highlighted(w, "BOTTOM")[0]), ("R1", set()))
        w._btn_top_view.click()
        self.assertEqual(self.highlighted(w)[0], {"R1"})
        self.assertEqual(self.message(w), "R1 — top side — 10k")

    def test_both_sides_stays(self):
        w = self.w
        w._btn_both_view.click()
        self.process()
        for text in ("R4", "TP1"):
            with self.subTest(text):
                self.find(text)
                self.assertEqual(self.view(), main.BOTH)
                self.assertEqual([self.highlighted(w, side)[0] for side in ("TOP", "BOTTOM")],
                                 [set(), {text}])
                self.assertTrue(w._viewers["TOP"]._fitted)
                self.assertTrue(self.shown_around(w._viewers["BOTTOM"], text))
                self.assertIs(w._details.parent(), w._viewers["BOTTOM"])

    def test_a_part_that_is_not_in_the_bom(self):
        w = self.w
        w._btn_auto_save.setChecked(True)
        state = self.board.with_suffix(".popstate.json")
        before = state.read_bytes()
        for text, side, view in (("tp1", "bottom", "BOTTOM"), ("mh1", "top", "TOP")):
            with self.subTest(text):
                self.find(text)
                name = text.upper()
                self.assertEqual((self.view(), self.names(w)), (view, []))
                self.assertEqual(self.highlighted(w, view)[0], {name})
                self.assertEqual(self.message(w), f"{name} — {side} side — not in the BOM")
                self.assertEqual((self.card()["Side"], self.card()["BOM row"]),
                                 (side.title(), "Not in the BOM"))
                self.click_part(w, name, view, double=True)
                self.assertIn("cannot be placed", self.message(w))
        self.assertEqual((w._placement.placed, w._undo, w._placement.is_modified),
                         (set(), [], False))
        self.assertEqual(state.read_bytes(), before)

    def test_parts_that_share_a_designator(self):
        self.open(self.w, write_board(self.dir, "twins", rename={"R2": "R1"}))
        self.find("r1")
        self.assertEqual(self.highlighted(self.w)[0], {"R1"})
        self.assertEqual(self.w._viewers["TOP"]._markers_svg.count(">R1</text>"), 2)
        self.assertTrue(self.shown_around(self.w._viewers["TOP"], "R1"))  # both of them
        self.assertEqual(self.message(self.w),
                         "R1 — top side — 10k — 2 parts have this designator")

    def test_a_part_that_is_not_fitted(self):
        self.w._combo_variant.setCurrentText("Low cost")
        self.find("R3")
        self.assertEqual(self.message(self.w), "R3 — top side — 1k — DNP, not fitted")
        self.assertIn("do not fit", self.card()["Status"])

    def test_double_click_places_as_in_a_search(self):
        self.find("R1")
        self.click_part(self.w, "R1", double=True)
        self.assertEqual((self.w._placement.placed, self.w._found), ({"R1"}, "R1"))
        self.assertEqual(self.card()["Status"], "Placed")
        self.click_part(self.w, "R2", double=True)
        self.assertEqual(self.w._placement.placed, {"R1", "R2"})
        self.w._undo_toggle()
        self.assertEqual((self.w._placement.placed, self.w._found), ({"R1"}, "R1"))

    def test_what_ends_it(self):
        w = self.w
        w._change_units(lambda: w._placement.add_unit("B"))
        matches = {"R1", "R2"}
        for name, act, after in (
            ("edit", lambda: w._search_box.setText("R1 "), matches),
            ("empty", lambda: w._search_box.clear(), set()),
            ("row", lambda: w._select_row(4), matches),
            ("click on a row", lambda: w._bom_table.setCurrentCell(4, 0), matches),
            ("next", lambda: self.key(w, KEY.Key_Down), matches),
            ("previous", lambda: self.key(w, KEY.Key_Up), matches),
            ("place row", w._on_place_row, matches),
            ("next unplaced", w._btn_next_unplaced.click, matches),
            ("previous unplaced", lambda: w._on_step_unplaced(-1), matches),
            ("clear", w._btn_clear.click, matches),
            ("unit", w._btn_prev_unit.click, matches),
            ("variant", lambda: w._combo_variant.setCurrentText("Low cost"), {"R1"}),  # in a row of its own
            ("DNP", w._btn_dnp_view.click, {"C2", "R3"}),
            ("board", lambda: self.open(w), matches),
        ):
            with self.subTest(name):
                self.find("R1")
                self.assertEqual((w._found, self.highlighted(w)[0]), ("R1", {"R1"}))
                self.assertFalse(w._dnp_view)
                act()
                self.assertIsNone(w._found)
                self.assertEqual(self.highlighted(w)[0], after)
                self.assertNotIn("R1 — top", self.message(w))
                self.assertEqual(w._placement.placed, set())

    def test_escape_closes_the_card_first(self):
        w = self.w
        self.find("R1")
        self.key(w, KEY.Key_Escape)
        self.assertEqual((w._details.part, w._found), (None, "R1"))
        self.key(w, KEY.Key_Escape)
        self.assertEqual((w._found, self.highlighted(w)[0]), (None, {"R1", "R2"}))
        self.assertIn("Search: 1 row", self.message(w))

    def test_what_does_not_end_it(self):
        w = self.w
        self.find("R1")
        zoom = self.zoom(w._viewers["TOP"])
        w._btn_auto_zoom.setChecked(True)
        for act in (w._btn_hide_fitted.click, w._btn_search_refs.click, w._btn_silkscreen.click,
                    lambda: self.key(w, KEY.Key_Return, widget=w._search_box)):
            act()
            self.process()
            self.assertEqual((w._found, self.highlighted(w)[0]), ("R1", {"R1"}))
            self.assertEqual(self.message(w), "R1 — top side — 10k")
        self.assertAlmostEqual(self.zoom(w._viewers["TOP"]), zoom, places=6)
        w._combo_order.setCurrentIndex(w._combo_order.findData("name"))
        self.assertEqual(self.highlighted(w)[0], {"R1"})

    def test_it_leaves_the_dnp_view(self):
        w = self.w
        w._btn_dnp_view.click()
        self.find("U1")
        self.assertEqual((w._dnp_view, w._btn_dnp_view.isChecked()), (False, False))
        self.assertEqual(self.highlighted(w)[0], {"U1"})


class Variants(QtTest):
    def setUp(self):
        super().setUp()
        write_project(self.dir)
        self.w = self.loaded_window()

    def test_changing_it(self):
        w = self.w
        w._select_row(self.row(w, "100n"))
        w._combo_variant.setCurrentText("Full")
        self.assertEqual(self.names(w).count("10k"), 1)
        self.assertNotIn("4k7", self.names(w))
        self.assertEqual(w._active_bom[w._current_index][0].comment, "100n")

    def test_undo_across_a_change(self):
        w = self.w
        w._combo_variant.setCurrentText("Full")
        w._select_row(self.row(w, "10k"))
        w._on_place_row()
        w._combo_variant.setCurrentText("Low cost")  # R1 is in another row now
        w._undo_toggle()
        self.assertEqual(w._placement.placed, set())
        self.assertEqual(w._bom_table.item(self.row(w, "4k7"), 2).text(), "0")

    def test_dnp_view(self):
        w = self.w
        w._btn_dnp_view.click()
        self.assertEqual(self.highlighted(w)[0], {"C2", "R3"})
        w._combo_variant.setCurrentText("Full")
        self.assertEqual(self.highlighted(w)[0], set())
        w._on_place_row()
        self.assertEqual(w._placement.placed, set())

    def test_dnp_parts_are_not_placed_with_their_row(self):
        self.w._select_row(self.row(self.w, "100n"))
        self.w._on_place_row()
        self.assertEqual(self.w._placement.placed, {"C1", "C10"})


class Units(QtTest):
    def setUp(self):
        super().setUp()
        self.w = self.loaded_window()
        self.w._select_row(4)
        self.w._on_place_row()

    def test_new_and_back(self):
        w = self.w
        self.click_part(w, "R3", double=True)
        with mock.patch.object(main.QInputDialog, "getText", return_value=("Second", True)):
            w._btn_new_unit.click()
        self.assertEqual((w._placement.active_label, w._placement.placed), ("Second", set()))
        self.assertIn("Unit 2 of 2", w._lbl_progress.text())
        w._undo_toggle()  # was about the other unit
        self.assertEqual(w._placement.placed, set())
        self.assertEqual(w._bom_table.item(4, 2).text(), "0")
        w._btn_prev_unit.click()
        self.assertEqual(w._placement.placed, {"R1", "R2", "R3"})
        self.assertEqual(w._bom_table.item(4, 2).text(), "2")
        with mock.patch.object(main.QInputDialog, "getText", return_value=("second", True)):
            w._btn_rename_unit.click()
        self.assertEqual(self.errors, ["Unit Error"])

    def test_delete(self):
        w = self.w
        w._change_units(lambda: w._placement.add_unit("B"))
        w._btn_delete_unit.click()  # Discard is not Yes
        self.assertEqual((self.asked, w._combo_unit.count()), (["Delete Unit"], 2))
        self.answer = main.QMessageBox.StandardButton.Yes
        w._btn_delete_unit.click()
        self.assertEqual((w._placement.active_label, w._btn_delete_unit.isEnabled()),
                         ("Unit 1", False))

    def test_auto_save(self):
        self.w._btn_auto_save.setChecked(True)
        path = self.board.with_suffix(".popstate.json")
        self.assertEqual(json.loads(path.read_text())["units"][0]["placed"], ["R1", "R2"])
        self.assertFalse(self.w._placement.is_modified)
        with mock.patch("population_state.os.replace", side_effect=OSError("full")):
            self.click_part(self.w, "R1")
            self.w._select_row(5)
            self.w._on_place_row()
        self.assertIn("not saved", self.w._lbl_auto_save_error.text())
        self.assertTrue(self.w._placement.is_modified)


class Notes(QtTest):
    def setUp(self):
        super().setUp()
        self.w = self.loaded_window()

    def edit(self, act, keys) -> None:
        """Open an editor with act(), and press the keys in it."""
        def in_editor():
            editor = QApplication.activeModalWidget()
            editor.activateWindow()
            self.wait_for(lambda: editor.isAncestorOf(QApplication.focusWidget() or self.w),
                          "the editor to have the focus")
            for key in keys:
                target = QApplication.focusWidget()
                if isinstance(key, str):
                    QTest.keyClicks(target, key)
                else:
                    QTest.keyClick(target, *key)
            seen.append(editor)
            if editor.isVisible():
                editor.reject()

        seen = []
        main.QTimer.singleShot(0, in_editor)
        act()
        self.assertTrue(seen)
        self.process()

    def test_part(self):
        w = self.w
        w._select_row(4)
        # The keys are for the text: no part is placed, no row skipped
        self.edit(lambda: w._on_edit_part_note("R1"),
                  ["n 0", (KEY.Key_Return, SHIFT), "b", (KEY.Key_Return,)])
        self.assertEqual(w._placement.part_notes["R1"].text, "n 0\nb")
        self.assertEqual((w._placement.placed, w._current_index), (set(), 4))
        self.assertIn("n 0", w._bom_table.item(4, 4).toolTip())
        self.edit(lambda: w._on_edit_part_note("R1"), ["x", (KEY.Key_Escape,)])
        self.assertEqual(w._placement.part_notes["R1"].text, "n 0\nb")

    def test_undo_in_the_editor_is_about_the_text(self):
        w = self.w
        w._select_row(4)
        w._on_place_row()
        self.edit(lambda: w._on_edit_part_note("R1"),
                  ["abc", (KEY.Key_Z, CTRL), "d", (KEY.Key_Return,)])
        self.assertEqual(w._placement.part_notes["R1"].text, "d")
        self.assertEqual(w._placement.placed, {"R1", "R2"})

    def test_line_and_filter(self):
        w = self.w
        self.edit(lambda: w._on_edit_line_note(1), ["reel B", (KEY.Key_Return, CTRL)])
        self.assertEqual(w._placement.line_notes[w._active_bom[1][0].key].text, "reel B")
        w._btn_issues_only.click()
        self.assertEqual(self.names(w), ["LED green 0603"])
        w._btn_issues_only.click()
        self.search(w, "reel")
        self.assertEqual(self.names(w), ["LED green 0603"])

    def test_issues_and_markers(self):
        w = self.w
        w._placement.set_part_note("R1", "problem", "")
        w._show_other_placement()
        self.assertIn("1 issue", w._lbl_progress.text())
        self.assertTrue(w._viewers["TOP"]._markers_svg)
        w._btn_notes.click()
        self.assertFalse(w._viewers["TOP"]._markers_svg)


class Exports(QtTest):
    def export(self, window, kind: str, name: str) -> bytes:
        path = self.dir / name
        with mock.patch.object(main.QFileDialog, "getSaveFileName", return_value=(str(path), "")):
            window._on_export(kind)
        self.assertEqual(self.message(window), f"Exported: {name}")
        return path.read_bytes()

    def test_each(self):
        w = self.loaded_window()
        w._combo_order.setCurrentIndex(w._combo_order.findData("name"))
        self.assertIn("1,1,1k,".encode(), self.export(w, "csv", "a.csv"))
        self.assertIn(b"Progress: board.PcbDoc", self.export(w, "report", "a.html"))
        self.search(w, "10k")
        w._act_only_shown.setChecked(True)
        pdf = self.export(w, "sheets", "a.pdf")
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertEqual(self.export(w, "csv", "b.csv").count(b"\r\n"), 2)


if __name__ == "__main__":
    unittest.main()
