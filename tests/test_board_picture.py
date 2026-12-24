"""The board's SVG: extents of shapes, clean-up, layers, finding the part at a point."""
from __future__ import annotations

import json
import math
import unittest
import xml.etree.ElementTree as ET
from types import SimpleNamespace

import support
from fixtures import BOARD, Part, component, make_model
from pcb_model import (
    DNP_MARKER_COLOR, PLACED_MARKER_COLOR, SELECT_HIGHLIGHT_COLOR, SVG_NS, _element_bounds,
    _svg_path_bounds,
)


def shape(text: str) -> ET.Element:
    return ET.fromstring(text.replace(" ", f' xmlns="{SVG_NS}" ', 1))


def tag(elem: ET.Element) -> str:
    return elem.tag.rsplit("}", 1)[-1]


class BoundsTest(unittest.TestCase):
    def assert_box(self, got, want):
        self.assertIsNotNone(got)
        for a, b in zip(got, want, strict=True):
            self.assertAlmostEqual(a, b, places=6, msg=f"{got} is not {want}")


class PathBounds(BoundsTest):
    def test_paths(self):
        for path, want in {
            "M 0 0 L 10 0 L 10 5 Z": (0, 0, 10, 5),
            # Relative, after Z and with the command left out
            "m 10 10 l 5 0 0 5 -5 0 z": (10, 10, 15, 15),
            "m 10 10 l 5 5 z l -3 -3": (7, 7, 15, 15),
            "m 1 1 2 2 2 -5": (1, -2, 5, 3),
            "M0 0 H10 V5 h-12 v-9": (-2, -4, 10, 5),
            "M1e1,-2.5E0L.5-3": (.5, -3, 10, -2.5),
            # Curves, by their control points
            "M0 0 C 1 5 4 -2 6 0": (0, -2, 6, 5),
            "M0 0 C 0 1 2 4 4 4 S 6 9 8 4": (0, 0, 8, 9),
            "M0 0 q 2 4 4 0 t 4 0": (0, -4, 8, 4),
            # Arcs reach further than their end points
            "M 0 0 A 5 5 0 0 1 10 0": (0, -5, 10, 0),
            "M 0 0 A 5 5 0 0 0 10 0": (0, 0, 10, 5),
            "M 3 3 a 5 5 0 0 1 10 0": (3, -2, 13, 3),
            "M 10 5 A 5 5 0 1 1 0 5 A 5 5 0 1 1 10 5": (0, 0, 10, 10),
            "M 5 0 A 5 5 0 0 1 10 5": (5, 0, 10, 5),
            "M 5 0 A 5 5 0 1 0 10 5": (0, 0, 10, 10),
            "M 0 0 A 1 1 0 0 1 10 0": (0, -5, 10, 0),  # radius too small: scaled up
        }.items():
            with self.subTest(path):
                self.assert_box(_svg_path_bounds(path), want)

    def test_nothing(self):
        self.assertIsNone(_svg_path_bounds(""))

    def test_rotated_ellipse_arc_against_points_on_it(self):
        rx, ry, turn = 6.0, 2.0, math.radians(30)
        points = [(rx * math.cos(t) * math.cos(turn) - ry * math.sin(t) * math.sin(turn),
                   rx * math.cos(t) * math.sin(turn) + ry * math.sin(t) * math.cos(turn))
                  for t in (i * math.tau / 3600 for i in range(3600))]
        (x0, y0), (x1, y1) = points[0], points[1800]
        got = _svg_path_bounds(f"M {x0} {y0} A {rx} {ry} 30 0 1 {x1} {y1} A {rx} {ry} 30 0 1 {x0} {y0}")
        want = [f(p[i] for p in points) for f in (min, max) for i in (0, 1)]
        for a, b in zip(got, want):
            self.assertAlmostEqual(a, b, places=4)


class ShapeBounds(BoundsTest):
    def test_shapes(self):
        half = math.sqrt(2)
        for text, want in {
            '<rect x="1" y="2" width="4" height="2"/>': (1, 2, 5, 4),
            '<circle cx="5" cy="5" r="2"/>': (3, 3, 7, 7),
            '<ellipse cx="5" cy="5" rx="2" ry="1"/>': (3, 4, 7, 6),
            '<line x1="5" y1="1" x2="2" y2="7"/>': (2, 1, 5, 7),
            '<polygon points="1,0 3,0 4,1 4,3 3,4 1,4 0,3 0,1"/>': (0, 0, 4, 4),
            '<polyline points="1e0 -2 3 4.5 -1 .5"/>': (-1, -2, 3, 4.5),
            '<rect x="0" y="0" width="4" height="2" transform="rotate(-90 2 1)"/>': (1, -1, 3, 3),
            '<rect x="0" y="0" width="4" height="2" transform="translate(10 20) rotate(90 2 1)"/>':
                (11, 19, 13, 23),
            # Exact, not the box of the rotated box
            '<polygon points="0,-2 2,0 0,2 -2,0" transform="rotate(45)"/>':
                (-half, -half, half, half),
            '<ellipse cx="0" cy="0" rx="2" ry="2" transform="rotate(45)"/>': (-2, -2, 2, 2),
        }.items():
            with self.subTest(text):
                self.assert_box(_element_bounds(shape(text)), want)

    def test_no_extent(self):
        for text in ('<polygon points=""/>', '<text x="1"/>', '<rect x="a"/>'):
            with self.subTest(text):
                self.assertIsNone(_element_bounds(shape(text)))


class CleanUp(unittest.TestCase):
    def setUp(self):
        self.model = make_model()
        self.elements = [e for e in ET.fromstring(self.model.base_svg).iter()]

    def test_only_what_matters_for_assembly_is_left(self):
        self.assertEqual({e.get("data-layer-role") for e in self.elements if e.get("data-component")},
                         {"copper", "paste", "silkscreen"})
        self.assertFalse([e for e in self.elements if e.get("data-hole-owner") == "via"])
        self.assertFalse([e for e in self.elements
                          if e.get("data-net-index") and not e.get("data-component")])

    def test_silkscreen_is_hidden_until_asked_for(self):
        silkscreen = [e for e in self.elements if e.get("data-layer-role") == "silkscreen"]
        self.assertEqual(len([e for e in silkscreen if tag(e) == "line"]), len(BOARD) + 1)
        for elem in silkscreen:
            self.assertEqual(elem.get("display"), "none")
            self.assertIn("silkscreen-element", elem.get("class"))

    def test_pin_1_is_marked(self):
        for elem in self.elements:
            if elem.get("data-pad-designator"):
                self.assertEqual(elem.get("fill") == "url(#pin1-stripe)",
                                 elem.get("data-pad-designator") == "1")
        self.assertEqual(sum(e.get("id") == "pin1-stripe" for e in self.elements), 1)

    def test_picture_is_the_board_outline_and_a_margin(self):
        self.assertEqual(self.model.viewbox, (-1, -1, 102, 62))

    def test_silkscreen_does_not_make_a_part_larger(self):
        """The lines of an outline often run well beyond the part."""
        self.assertEqual(self.model.component_bounds["C1"], (8, 9, 12, 11))

    def test_broken_svg_does_not_stop_the_load(self):
        self.assertEqual(make_model(svg="<svg").base_svg, "<svg")


class PartAtPoint(unittest.TestCase):
    def test_hits(self):
        model = make_model()
        self.assertEqual(model.component_at_svg(10, 10), "C1")
        self.assertIsNone(model.component_at_svg(10, 14))
        self.assertIsNone(model.component_at_svg(10, 10, exclude={"C1"}))
        self.assertIsNone(model.component_at_svg(10, 10, allowed={"R1"}))
        self.assertEqual(model.component_at_svg(10, 10, exclude={"C1"}, allowed={"C1"}), "C1")

    def test_between_two_parts_of_the_same_name(self):
        """Clicks between them used to go to them instead of to the part that is there."""
        model = make_model([Part(component("R1", uid="A"), 10, 10),
                            Part(component("U1"), 50, 10),
                            Part(component("R1", uid="B"), 90, 10)])
        self.assertEqual(model.component_at_svg(50, 10), "U1")
        self.assertIsNone(model.component_at_svg(30, 10))
        self.assertEqual(model.component_at_svg(90, 10), "R1")

    def test_the_smaller_of_two_overlapping_parts(self):
        model = make_model([Part(component("C1"), 50, 30), Part(component("U1"), 50, 30, 20, 20)])
        self.assertEqual(model.component_at_svg(50, 30), "C1")
        self.assertEqual(model.component_at_svg(58, 30), "U1")

    def test_hidden_parts_per_side(self):
        model = make_model()
        self.assertEqual(model.hidden_designators_for_side("TOP"), {"C3", "R4", "U2"})
        self.assertEqual(model.hidden_designators_for_side("BOTTOM"),
                         {"C1", "C2", "C10", "R1", "R2", "R3", "D1", "D2", "J1", "J2", "U1"})
        self.assertEqual(model.hidden_designators_for_side("BOTH"), frozenset())


class Layers(unittest.TestCase):
    def setUp(self):
        self.model = make_model()

    def pads(self, svg: str) -> list[ET.Element]:
        return [e for e in ET.fromstring(svg).iter() if tag(e) == "rect"]

    def test_board_layer(self):
        nothing = frozenset()
        full = self.pads(self.model.board_layer_svg(nothing, False, False))
        self.assertEqual(len(full), 4 * len(BOARD))  # two pads, each with paste
        self.assertEqual({e.get("opacity") for e in full}, {None})
        dimmed = self.pads(self.model.board_layer_svg(frozenset({"C3"}), False, True))
        self.assertEqual(len(dimmed), 4 * (len(BOARD) - 1))
        self.assertEqual({e.get("opacity") for e in dimmed}, {"0.20"})

    def test_silkscreen_on_the_board_layer(self):
        def lines(show):
            svg = self.model.board_layer_svg(frozenset(), show, False)
            return [e for e in ET.fromstring(svg).iter() if tag(e) == "line"]

        self.assertEqual(len(lines(False)), 0)
        self.assertEqual({e.get("display") for e in lines(True)}, {"inline"})

    def test_selection_layer(self):
        svg, boxes = self.model.selection_layer(frozenset({"C1", "C3"}), frozenset({"C3"}), False)
        self.assertEqual(len(boxes), 1)
        x0, y0, x1, y1 = boxes[0]
        self.assertTrue(x0 <= 8 and y0 <= 9 and x1 >= 12 and y1 >= 11, boxes)
        self.assertIn(SELECT_HIGHLIGHT_COLOR, {e.get("fill") for e in self.pads(svg)})
        self.assertEqual(self.model.selection_layer(frozenset(), frozenset(), False), ("", []))

    def test_what_overlaps_the_selection_is_drawn_with_it(self):
        model = make_model([Part(component("C1"), 44, 30), Part(component("U1"), 50, 30, 20, 20),
                            Part(component("R9"), 10, 50)])
        svg, _boxes = model.selection_layer(frozenset({"C1"}), frozenset(), False)
        looks = [(e.get("fill"), e.get("opacity")) for e in self.pads(svg)]
        self.assertIn((SELECT_HIGHLIGHT_COLOR, None), looks)
        # One pad of U1 as well, with its paste, but not the other one or R9
        self.assertEqual(len(looks), 4 + 2)
        self.assertEqual(sum(opacity == "0.20" for _fill, opacity in looks), 2)

    def test_markers(self):
        svg = self.model.marker_layer_svg(frozenset({"C1"}), frozenset({"R3"}), frozenset({"U1"}),
                                          notes={"D1": "problem"})
        root = ET.fromstring(svg)
        self.assertIn(PLACED_MARKER_COLOR, svg)
        self.assertIn(DNP_MARKER_COLOR, svg)
        self.assertIn("U1", [e.text for e in root.iter() if tag(e) == "text"])
        self.assertEqual(self.model.marker_layer_svg(frozenset(), frozenset(), frozenset()), "")

    def test_label_text_is_never_rounded_to_nothing(self):
        """Qt rounds font-size to whole pixels: at the size on the board it would be 0."""
        svg = self.model.marker_layer_svg(frozenset(), frozenset(), frozenset({"C1"}))
        label = next(e for e in ET.fromstring(svg).iter() if tag(e) == "text")
        self.assertGreaterEqual(float(label.get("font-size")), 10)

    def test_hostile_designators_stay_text(self):
        name = '"><script>&'
        model = make_model([Part(component(name), 10, 10)])
        names = frozenset({name})
        root = ET.fromstring(model.marker_layer_svg(names, names, names, notes={name: ""}))
        self.assertNotIn("script", {tag(e) for e in root.iter()})
        self.assertIn(name, [e.text for e in root.iter()])

    def test_paper(self):
        svg = self.model.paper_board_svg("TOP")
        self.assertEqual(len(self.pads(svg)), 2 * (len(BOARD) - 3))  # no paste, not the bottom
        self.assertNotIn("#FF0000", svg)
        marked = self.model.paper_selection_svg("TOP", ["C1"], frozenset({"C1"}), frozenset(), 5)
        self.assertIn(PLACED_MARKER_COLOR, marked)
        self.assertIn(">C1</text>", marked)


class Anchors(support.TempDirTest):
    """<board>.anchors.json, which puts a displaced channel back on the board."""

    def load(self, anchors: str | None):
        def placed(designator, x_mil, y_mil, path):
            return SimpleNamespace(designator=designator, source_hierarchical_path=path,
                                   get_x_mils=lambda: x_mil, get_y_mils=lambda: y_mil)

        path = self.dir / "board.PcbDoc"
        if anchors is not None:
            path.with_suffix(".anchors.json").write_text(anchors, encoding="utf-8")
        model = make_model(path=None)
        model.filepath = path
        root = ET.fromstring(model.base_svg)
        model._pcbdoc = SimpleNamespace(
            board=SimpleNamespace(origin_x=0, origin_y=0,
                                  outline=SimpleNamespace(bounding_box=(0, 0, 4000, 2400))),
            components=[placed("C1", 5000, 1000, "A"), placed("C2", 5000, 1200, "A"),
                        placed("R1", 1000, 1000, "A"), placed("R2", 5000, 1000, "B")])
        model._apply_channel_routing_corrections(root)
        moved = {e.get("data-component"): e.get("transform") for e in root.iter()
                 if e.get("transform")}
        return moved, model.warnings

    def test_moves_the_parts_of_the_channel_that_are_off_the_board(self):
        moved, warnings = self.load('{"C1": [25.4, 50.8]}')  # 1000, 2000 mil
        self.assertEqual(moved, dict.fromkeys(("C1", "C2"), "translate(-101.6000 -25.4000)"))
        self.assertEqual(warnings, [])

    def test_without_a_file(self):
        self.assertEqual(self.load(None), ({}, []))

    def test_mistakes_are_reported_and_ignored(self):
        for text in ("[1", "[]", '{"C1": [1]}', '{"C1": [1, "2"]}', '{"C1": [1, NaN]}',
                     '{"C1": [true, 2]}'):
            with self.subTest(text):
                moved, warnings = self.load(text)
                self.assertEqual(moved, {})
                self.assertIn("ignored board.anchors.json", warnings[0])

    def test_unknown_part(self):
        self.assertEqual(self.load(json.dumps({"X9": [1, 2]})),
                         ({}, ["anchor X9 is not on this board"]))


if __name__ == "__main__":
    unittest.main()
