"""Assembly variants: reading them from a .PrjPcb, and the BOM and DNP parts under them."""
from __future__ import annotations

import unittest

import support
from fixtures import BOARD, LOW_COST, Part, component, make_model, write_project
from pcb_model import PartOverride, Variant, parse_prjpcb_variants, sibling_project

BASE = "[No Variations]"


class Parsing(support.TempDirTest):
    def parse(self, text: str, encoding: str = "utf-8"):
        path = self.dir / "p.PrjPcb"
        path.write_bytes(text.encode(encoding))
        return parse_prjpcb_variants(path)

    def test_the_made_up_project(self):
        current, variants = parse_prjpcb_variants(write_project(self.dir))
        self.assertEqual(current, "Low cost")
        self.assertEqual(list(variants), [BASE, "Low cost", "Full"])
        low_cost = variants["Low cost"]
        self.assertEqual(low_cost.dnp, {"R3", "C2"})
        self.assertEqual(low_cost.dnp_ids, (("R3", "\\UIDR3"), ("C2", "\\UIDC2")))
        self.assertEqual(low_cost.overrides, (
            PartOverride("R1", "\\UIDR1", True, "RES_4K7", "0402",
                         {"Comment": "4k7", "Value": "4k7", "MPN": "RC-4K7"}),
            PartOverride("U1", "\\UIDU1", params={"Rating": "125C"})))
        self.assertEqual(variants["Full"], Variant())

    def test_encodings(self):
        text = "[Design]\nCurrentVariant=Prüfling µ\n[ProjectVariant1]\nDescription=Prüfling µ\n"
        for encoding in ("cp1252", "utf-8", "utf-8-sig", "utf-16"):
            with self.subTest(encoding):
                current, variants = self.parse(text, encoding)
                self.assertEqual(current, "Prüfling µ")
                self.assertIn("Prüfling µ", variants)

    def test_names(self):
        """Of two variants with the same name only the last used to be there."""
        _current, variants = self.parse(
            "[ProjectVariant1]\nDescription=A\nVariation1=Designator=R1|Kind=1\n"
            "[ProjectVariant2]\nDescription=A\nVariation1=Designator=R2|Kind=1\n"
            "[ProjectVariant3]\nDescription=\nName=B\n"
            "[ProjectVariant7]\nVariation1=Designator=R3|Kind=1\n")
        self.assertEqual({name: set(v.dnp) for name, v in variants.items()},
                         {BASE: set(), "A": {"R1"}, "A_1": {"R2"}, "B": set(),
                          "Variant 7": {"R3"}})

    def test_an_unknown_current_variant_is_not_used(self):
        self.assertEqual(self.parse("CurrentVariant=Gone\n")[0], BASE)

    def test_only_kind_1_is_not_fitted(self):
        _current, variants = self.parse(
            "[ProjectVariant1]\nDescription=A\nVariation1=Designator=R1|Kind=0\n"
            "Variation2=Designator=R2|Kind=1\nVariation3=Designator=R3|Kind=2|AlternatePart=X\n"
            "Variation4=broken\nVariation5\n")
        self.assertEqual(variants["A"].dnp, {"R2"})
        self.assertEqual([o.designator for o in variants["A"].overrides], ["R3"])

    def test_parameters_without_a_row_of_their_part(self):
        _current, variants = self.parse(
            "[ProjectVariant1]\nDescription=A\n"
            "ParamVariation1=ParameterName=Value|VariantValue=4k7\nParamDesignator1=R9\n"
            "ParamVariation2=ParameterName=Value|VariantValue=1k\nParamDesignator3=R8\n")
        self.assertEqual(variants["A"].overrides, (PartOverride("R9", params={"Value": "4k7"}),))


class SiblingProject(support.TempDirTest):
    def test_only_if_there_is_just_one(self):
        board = self.dir / "board.PcbDoc"
        self.assertIsNone(sibling_project(board))
        first = write_project(self.dir, "one")
        self.assertEqual(sibling_project(board), first)
        write_project(self.dir, "two")
        self.assertIsNone(sibling_project(board))
        self.assertIsNone(sibling_project(self.dir / "no such folder" / "board.PcbDoc"))


class NotFitted(unittest.TestCase):
    def dnp(self, *rows, parts=BOARD):
        return make_model(parts).dnp_parts(Variant(frozenset(d for d, _ in rows), (), rows))

    def test_by_designator(self):
        self.assertEqual(self.dnp(("R1", "")), {"R1"})

    def test_the_unique_id_counts_more_than_the_designator(self):
        """After a re-annotation, or with a placeholder for a designator."""
        self.assertEqual(self.dnp(("C?", "\\UIDC2")), {"C2"})
        self.assertEqual(self.dnp(("R1", "\\uidr2")), {"R2"})

    def test_designator_if_the_id_is_unknown_or_shared(self):
        self.assertEqual(self.dnp(("R1", "\\GONE")), {"R1"})
        parts = [Part(component(d, uid="SAME"), 10 * i, 10) for i, d in enumerate(("R1", "R2"), 1)]
        self.assertEqual(self.dnp(("R2", "SAME"), parts=parts), {"R2"})

    def test_not_on_the_board(self):
        self.assertEqual(self.dnp(("X9", "")), {"X9"})
        model = make_model()
        _bom, note = model.apply_variant(Variant(frozenset({"X9"}), (), (("X9", ""),)))
        self.assertIn("leaves out X9, not found on this board", note)


class EffectiveBom(support.TempDirTest):
    def setUp(self):
        super().setUp()
        self.model = make_model()

    def apply(self, *overrides: PartOverride, **variant):
        bom, note = self.model.apply_variant(Variant(overrides=overrides, **variant))
        return {tuple(e.designators): e for e in bom}, note

    def test_the_made_up_variant(self):
        _current, variants = parse_prjpcb_variants(write_project(self.dir))
        bom, note = self.model.apply_variant(variants["Low cost"])
        self.assertEqual(self.model.dnp_parts(variants["Low cost"]), {"C2", "R3"})
        rows = {tuple(e.designators): e for e in bom}
        alternate = rows[("R1",)]
        self.assertEqual((alternate.comment, alternate.part_number, alternate.footprint,
                          alternate.variant_badge), ("4k7", "RC-4K7", "0402", "ALT"))
        self.assertEqual(alternate.variant_note.split("\n"),
                         ["Variant: alternate for 10k (R1)",
                          "Footprint differs in this variant: 0603 → 0402 (R1)"])
        self.assertIn(("R2", "R4"), rows)
        self.assertEqual(rows[("U1",)].variant_badge, "VAR")
        self.assertIn("Rating: 85C → 125C", rows[("U1",)].variant_note)
        self.assertIn(("C1", "C2", "C3", "C10"), rows)  # DNP parts stay in their row
        self.assertEqual(note, "2 substituted part(s)")

    def test_a_variant_that_swaps_nothing_has_the_base_bom(self):
        bom, note = self.model.apply_variant(Variant(frozenset({"R1"}), (), (("R1", ""),)))
        self.assertIs(bom, self.model.bom)
        self.assertEqual(note, "")

    def test_a_swapped_part_joins_the_row_of_identical_ones(self):
        rows, _note = self.apply(PartOverride("R3", params={"Value": "10k"}))
        self.assertIn(("R1", "R2", "R3", "R4"), rows)
        self.assertNotIn(("R3",), rows)

    def test_an_alternate_never_shows_the_number_of_the_part_it_replaces(self):
        rows, _note = self.apply(PartOverride("U1", alternate=True, part="OTHER"))
        self.assertEqual((rows[("U1",)].comment, rows[("U1",)].part_number), ("OTHER", "OTHER"))
        self.assertEqual(rows[("U1",)].description, "")
        rows, _note = self.apply(PartOverride("U1", alternate=True))
        self.assertEqual(rows[("U1",)].comment, "(No Comment)")

    def test_a_base_part_that_only_has_a_description(self):
        """It is named once, not as "LED — LED"."""
        rows, _note = self.apply(PartOverride("D1", alternate=True, part="LED_RED"))
        self.assertEqual(rows[("D1",)].substitutes["D1"].details, "Alternate for LED green 0603")

    def test_blanked_parameters_do_not_split_a_row(self):
        rows, note = self.apply(PartOverride("R1", params={"Tolerance": ""}))
        self.assertIn(("R1", "R2", "R4"), rows)
        self.assertEqual(note, "")

    def test_changes_to_parts_not_in_the_bom_are_reported(self):
        _rows, note = self.apply(PartOverride("X9", params={"Value": "1"}))
        self.assertIn("not applied to X9", note)

    def test_the_base_is_not_changed(self):
        before = [(e.key, tuple(e.designators)) for e in self.model.bom]
        self.apply(PartOverride("R1", alternate=True, part="X"))
        self.assertEqual([(e.key, tuple(e.designators)) for e in self.model.bom], before)

    def test_file_lines_end_to_end(self):
        """The text of the project is what write_project says it is."""
        self.assertIn("Kind=2|AlternatePart=RES_4K7", LOW_COST)


if __name__ == "__main__":
    unittest.main()
