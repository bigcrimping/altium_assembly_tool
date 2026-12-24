"""How the BOM groups, names and orders parts."""
from __future__ import annotations

import unittest

import support  # noqa: F401  (first, see there)
from bom_order import ASSEMBLY_RULES, ORDERS, assembly_rank, ordered, positions
from fixtures import ROWS, Part, component, make_bom, make_model
from pcb_model import NO_COMMENT, BomEntry, _natural_key


def rows(*components) -> list[tuple[str, list[str]]]:
    return [(entry.comment, entry.designators) for entry in make_bom(*components)]


class OnePart(unittest.TestCase):
    """Finding a part by its designator, and the side it is on."""

    def setUp(self):
        self.model = make_model()

    def test_find(self):
        for text, want in {"U1": "U1", "u1": "U1", "  tp1 ": "TP1", "mh1": "MH1", "R": None,
                           "U1 U2": None, "10k": None, "": None, "  ": None}.items():
            with self.subTest(text):
                self.assertEqual(self.model.find_designator(text), want)

    def test_designators_that_differ_in_case(self):
        model = make_model([Part(component("r1"), 10, 10), Part(component("R1"), 30, 10)])
        self.assertEqual([model.find_designator(text) for text in ("r1", "R1")], ["r1", "R1"])

    def test_side(self):
        for designator, side in {"C1": "TOP", "C3": "BOTTOM", "U2": "BOTTOM", "MH1": "TOP",
                                 "TP1": "BOTTOM", "nowhere": None}.items():
            with self.subTest(designator):
                self.assertEqual(self.model.designator_side(designator), side)

    def test_a_side_that_is_not_known_is_not_made_up(self):
        model = make_model([Part(component("X1", kind=1, layer=""), 10, 10)])
        self.assertEqual((model.find_designator("x1"), model.designator_side("X1")), ("X1", None))

    def test_parts_that_share_a_designator(self):
        model = make_model([Part(component("R1"), 10, 10), Part(component("R1"), 50, 10)])
        self.assertEqual(model.instance_bounds("R1"), [(8, 9, 12, 11), (48, 9, 52, 11)])
        self.assertEqual(model.instance_bounds("R2"), [])


class Grouping(unittest.TestCase):
    def test_the_made_up_board(self):
        self.assertEqual([(e.comment, e.designators) for e in make_model().bom], list(ROWS))

    def test_parts_without_a_comment_share_a_row_by_description(self):
        """They used to get a row each, called "(No Comment)"."""
        cap = dict(footprint="1206", description="4.7uF X7R 50V")
        bom = make_bom(component("C3", **cap), component("C2", **cap),
                       component("C28_LED_1", **cap))
        self.assertEqual([(e.comment, e.designators) for e in bom],
                         [("4.7uF X7R 50V", ["C2", "C3", "C28_LED_1"])])
        self.assertEqual(bom[0].description, "4.7uF X7R 50V")
        self.assertEqual(bom[0].part_number, "")

    def test_description_rows_are_split_by_footprint_and_description(self):
        self.assertEqual(len(rows(
            component("C1", description="4.7uF", footprint="0603"),
            component("C2", description="4.7uF", footprint="0805"),
            component("C3", description="10uF", footprint="0603"))), 3)

    def test_parts_with_nothing_to_go_by_get_a_row_each(self):
        self.assertEqual(rows(component("J2"), component("J1")),
                         [(NO_COMMENT, ["J1"]), (NO_COMMENT, ["J2"])])

    def test_a_blank_comment_does_not_hide_the_value(self):
        self.assertEqual(rows(component("R1", Comment=" ", Value="10k", description="Resistor")),
                         [("10k", ["R1"])])

    def test_a_description_does_not_replace_a_comment_or_part_number(self):
        bom = make_bom(component("R1", Comment="10k", description="Resistor"),
                       component("U1", MPN="X1", description="Chip"))
        self.assertEqual([e.comment for e in bom], ["10k", "X1"])

    def test_keys_that_line_notes_are_stored_by(self):
        """A change of these would lose the line notes in existing progress files."""
        bom = make_bom(component("R1", Comment="10k", Value="10k", MPN="RC-10K"),
                       component("R2", Comment="RES", Value="1k"),
                       component("U1", attrs={"library_ref": "LIB"}),
                       component("Y1", description="Crystal"), component("Z1"))
        self.assertEqual([e.key for e in bom], [
            ("pn", "RC-10K", "10k", "10k", "0603"),
            ("comment", "RES", "1k", "0603"),
            ("pn", "LIB", "", "", "0603"),
            ("desc", "Crystal", "", "0603"),
            ("desig", "Z1", "0603"),
        ])

    def test_different_values_never_share_a_row(self):
        library = {"library_ref": "RES_0603"}  # a generic one, the same for all values
        for name, first, second in (
            ("comment", dict(Comment="10k"), dict(Comment="1k")),
            ("value only", dict(Value="10k"), dict(Value="1k")),
            ("generic comment", dict(Comment="RES", Value="10k"), dict(Comment="RES", Value="1k")),
        ):
            with self.subTest(name):
                self.assertEqual(len(rows(component("R1", attrs=library, **first),
                                          component("R2", attrs=library, **second))), 2)
                self.assertEqual(len(rows(component("R1", **first), component("R2", **second))), 2)

    def test_part_number_comes_from_the_most_specific_field(self):
        for expected, comp in (
            ("M1", component("U1", MPN="M1", Part_Number="P1", attrs={"library_ref": "L1"})),
            ("P1", component("U1", Part_Number="P1", attrs={"library_ref": "L1"})),
            ("L1", component("U1", attrs={"library_ref": "L1"})),
            ("m1", component("U1", mpn="m1")),  # names are case-insensitive
            ("L1", component("U1", MPN=" ", attrs={"library_ref": "L1"})),
        ):
            with self.subTest(expected):
                self.assertEqual(make_bom(comp)[0].part_number, expected)

    def test_kinds_that_are_not_for_the_bom_are_left_out(self):
        kinds = {kind: bool(rows(component("X1", kind=kind, Comment="x"))) for kind in range(6)}
        self.assertEqual(kinds, {0: True, 1: False, 2: False, 3: True, 4: False, 5: False})

    def test_sides(self):
        entry = make_model().bom[0]
        self.assertEqual((entry.top_refs, entry.bot_refs), (["C1", "C2", "C10"], ["C3"]))

    def test_distributor_links(self):
        links = dict(BomEntry("a&b/ü #1", 1, ["X1"]).distributor_links())
        self.assertTrue(links["Digi-Key"].endswith("?keywords=a%26b%2F%C3%BC%20%231"), links)
        self.assertEqual(BomEntry(NO_COMMENT, 1, ["X1"]).distributor_links(), [])


class Order(unittest.TestCase):
    def test_natural_order(self):
        refs = ["R10", "r2", "R1", "C5", "R2A", "TP", "C28_LED_10", "C28_LED_2"]
        self.assertEqual(sorted(refs, key=_natural_key),
                         ["C5", "C28_LED_10", "C28_LED_2", "R1", "r2", "R2A", "R10", "TP"])

    def setUp(self):
        self.bom = make_model().bom

    def names(self, order: str, to_place=lambda e: e.quantity) -> list[str]:
        return [e.comment for e in ordered(self.bom, order, to_place)]

    def test_each_order(self):
        blank = [NO_COMMENT, NO_COMMENT]
        self.assertEqual(self.names("designator"), [name for name, _parts in ROWS])
        self.assertEqual(self.names("name"),
                         ["1k", "10k", "100n", "LDO", "LED green 0603", "MCU", *blank])
        self.assertEqual(self.names("part_number")[-3:], ["LED green 0603", *blank])
        self.assertEqual(self.names("quantity")[:3], ["100n", "10k", "LED green 0603"])
        self.assertEqual(self.names("assembly"),
                         ["10k", "1k", "100n", "LED green 0603", "MCU", "LDO", *blank])

    def test_remaining_counts_what_is_left(self):
        left = {"MCU": 9, "1k": 5}
        self.assertEqual(self.names("remaining", lambda e: left.get(e.comment, 0))[:3],
                         ["MCU", "1k", "100n"])

    def test_positions_for_the_browser_agree(self):
        places = positions(self.bom)
        for order in ORDERS:
            if order in ("designator", "remaining"):
                continue
            with self.subTest(order):
                by_place = sorted(range(len(self.bom)), key=lambda i: places[i][order])
                self.assertEqual([self.bom[i] for i in by_place],
                                 ordered(self.bom, order, lambda e: 0))

    def test_assembly_rules(self):
        def rank(designator, **fields):
            return assembly_rank(make_bom(component(designator, **fields))[0])

        self.assertLess(rank("R1"), rank("C1"))
        self.assertLess(rank("C1"), rank("U1"))
        self.assertLess(rank("U1"), rank("C1", description="Electrolytic capacitor"))
        self.assertLess(rank("J1"), rank("R1", footprint="Through hole"))
        self.assertLess(rank("ZZ1"), rank("J1"))  # an unknown letter is not last
        self.assertEqual(len(ASSEMBLY_RULES), len(set(ASSEMBLY_RULES)))


if __name__ == "__main__":
    unittest.main()
