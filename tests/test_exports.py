"""The BOM, progress report and assembly sheets."""
from __future__ import annotations

import csv
import io
import re
import unittest
import xml.etree.ElementTree as ET

import support  # noqa: F401  (first, see there)
from exports import Export, _csv_text, bom_csv, picture_layout, report_html, sheets_html
from fixtures import BOARD, Part, component, make_model
from pcb_model import SVG_NS, PartOverride, Variant
from population_state import PopulationState

HOSTILE = '<img src=x onerror="alert(1)">&'


def export_of(model, dnp=frozenset(), state=None, variant="[No Variations]", bom=None) -> Export:
    return Export.of(model, variant, model.bom if bom is None else bom, dnp,
                     state or PopulationState())


class Csv(unittest.TestCase):
    def test_contents(self):
        model, state = make_model(), PopulationState()
        state.set_placed(["C1"], True)
        state.set_part_note("C2", "missing", "")
        state.set_line_note(model.bom[0].key, "", "use reel B")
        export = export_of(model, frozenset({"C10"}), state)
        data = bom_csv(export, export.rows())
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))  # or Excel takes it for ANSI
        rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"), newline="")))
        self.assertEqual(len(rows), 1 + len(model.bom))
        self.assertEqual(rows[1], ["1", "4", "100n", "CAP-100N", "Ceramic capacitor", "0603",
                                   "C1, C2, C10", "C3", "C10", "", "2", "2", "", "use reel B",
                                   "C2: Missing / out of stock"])

    def test_no_cell_is_run_as_a_formula(self):
        for text, want in {
            "=1+1": "'=1+1", "+1": "'+1", "-1": "'-1", "@x": "'@x", " =1": "' =1",
            "\t=1": "'\t=1", "\n=1": "'\n=1", "10k": "10k", "a=b": "a=b", "": "",
        }.items():
            with self.subTest(text):
                self.assertEqual(_csv_text(text), want)
        evil = "=cmd|'/c calc'!A1"
        model = make_model([Part(component("=R1", footprint=evil, description=evil, Comment=evil,
                                           MPN=evil), 10, 10)])
        state = PopulationState()
        state.set_line_note(model.bom[0].key, "", evil)
        for cell in list(csv.reader(io.StringIO(
                bom_csv(export_of(model, state=state), [0]).decode("utf-8-sig"))))[1]:
            self.assertFalse(cell.startswith("="), cell)

    def test_rows(self):
        model, state = make_model(), PopulationState()
        state.set_placed(["R3"], True)
        export = export_of(model, frozenset({"U1"}), state)
        self.assertEqual(export.rows(skip_complete=True), [0, 1, 2, 3, 4, 7])
        self.assertEqual(export.rows({5, 4}), [4, 5])
        self.assertEqual(export.rows({5}, skip_complete=True), [])

    def test_file_name(self):
        self.assertEqual(export_of(make_model()).file_name("BOM.csv"), "board_BOM.csv")
        self.assertEqual(export_of(make_model(), variant='A/B:"C"').file_name("BOM.csv"),
                         "board_A_B__C__BOM.csv")


class Report(unittest.TestCase):
    def test_contents(self):
        model, state = make_model(), PopulationState()
        state.set_placed(["R1"], True)
        state.set_part_note("R2", "problem", "lifted pad")
        state.set_part_note("X9", "", "gone")
        state.add_unit("Second")
        text = report_html(export_of(model, frozenset({"R3"}), state))
        self.assertIn("<td>Unit 1</td><td>2/14</td><td>14%</td><td>1</td>", text)
        self.assertIn('<tr class="active"><td>Second</td><td>1/14</td>', text)
        self.assertIn("<td>Batch of 2</td><td>3/28</td>", text)
        self.assertIn("lifted pad", text)
        self.assertIn("not on this board", text)
        self.assertIn("Still to place on Second", text)
        self.assertIn("<td>R1, R2</td><td>R4</td>", text)

    def test_100_percent_means_complete(self):
        parts = [Part(component(f"R{i}", Comment="1k"), 10, 10) for i in range(1, 301)]
        model, state = make_model(parts), PopulationState()
        state.set_placed([f"R{i}" for i in range(1, 300)], True)
        self.assertIn("<td>299/300</td><td>99%</td>", report_html(export_of(model, state=state)))

    def test_nothing_in_it_is_markup_or_loaded(self):
        model = make_model([Part(component(HOSTILE, footprint=HOSTILE, description=HOSTILE,
                                           Comment=HOSTILE, MPN=HOSTILE), 10, 10)])
        state = PopulationState()
        state.rename_unit(state.active_unit, HOSTILE)
        state.set_part_note(HOSTILE, "problem", HOSTILE)
        state.set_line_note(model.bom[0].key, "", HOSTILE)
        export = export_of(model, state=state, variant=HOSTILE)
        for name, text in (("report", report_html(export)), ("sheets", sheets_html(export, [0]))):
            with self.subTest(name):
                self.assertNotIn("<img", text)
                self.assertIn("default-src 'none'", text)


class Sheets(unittest.TestCase):
    def test_a_page_per_row_and_a_picture_per_side(self):
        model = make_model()
        text = sheets_html(export_of(model), range(len(model.bom)))
        self.assertEqual(text.count("<section>"), len(model.bom))
        both = sum(1 for e in model.bom if e.top_refs and e.bot_refs)
        self.assertEqual(text.count("<figure>"), len(model.bom) + both)
        self.assertEqual(text.count("scale(-1 1)"), sum(bool(e.bot_refs) for e in model.bom))
        self.assertEqual(text.count('id="board-TOP"'), 1)  # not one per picture

    def test_the_pictures_are_well_formed(self):
        model = make_model()
        text = sheets_html(export_of(model), [0])
        for svg in re.findall(r"<svg.*?</svg>", text, re.DOTALL):
            ET.fromstring(svg.replace("<svg", f'<svg xmlns="{SVG_NS}"', 1))

    def test_heading(self):
        model, state = make_model(), PopulationState()
        state.set_placed(["R1"], True)
        state.set_part_note("R2", "rework", "")
        bom, _note = model.apply_variant(Variant(overrides=(PartOverride("R3", params={"Value": "2k"}),)))
        text = sheets_html(export_of(model, frozenset({"R4"}), state, "Low <cost>", bom), [4, 5])
        self.assertIn("5. 10k</h1>", text)
        self.assertIn("4 (1 to place)" if len(bom[4].designators) == 4 else "3 (1 to place)", text)
        self.assertIn("☑&nbsp;R1", text)
        self.assertIn("☐&nbsp;R2&nbsp;<b>[R]</b>", text)
        self.assertIn("<s>R4</s>&nbsp;DNP", text)
        self.assertIn("Low &lt;cost&gt;", text)

    def test_layout_takes_the_larger_way(self):
        model = make_model()  # wide: 102 by 62
        self.assertFalse(picture_layout(model, 2, 186, 250)[1])
        self.assertTrue(picture_layout(model, 2, 186, 80)[1])

    def test_board_without_parts(self):
        model = make_model([p for p in BOARD if p.comp.designator == "MH1"])
        export = export_of(model)
        self.assertEqual(export.rows(), [])
        self.assertIn("0/0", report_html(export))


if __name__ == "__main__":
    unittest.main()
