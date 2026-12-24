"""Loads real boards, which are not part of the repository. Set AAT_TEST_BOARDS to a .PcbDoc file or
to a folder of them (several, with ; between them on Windows and : elsewhere). They are only read."""
from __future__ import annotations

import os
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

import support
from pcb_model import NO_COMMENT, PcbModel, parse_prjpcb_variants, sibling_project


def boards() -> list[Path]:
    found: list[Path] = []
    for text in filter(None, os.environ.get("AAT_TEST_BOARDS", "").split(os.pathsep)):
        path = Path(text)
        found += [path] if path.is_file() else sorted(
            p for p in path.rglob("*") if p.suffix.lower() == ".pcbdoc")
    return found


@unittest.skipUnless(support.HAS_ALTIUM_MONKEY, "altium-monkey is not installed")
@unittest.skipUnless(os.environ.get("AAT_TEST_BOARDS"),
                     "set AAT_TEST_BOARDS to a .PcbDoc file or a folder of them")
class RealBoards(unittest.TestCase):
    def test_boards_were_found(self):
        self.assertTrue(boards())

    def test_load(self):
        for path in boards():
            with self.subTest(path.name):
                model = PcbModel.load(path)
                ET.fromstring(model.base_svg)
                self.assertGreater(min(model.viewbox[2:]), 0)
                for entry in model.bom:
                    self.assertEqual(entry.quantity, len(entry.designators))
                    if entry.comment == NO_COMMENT:
                        self.assertEqual((entry.quantity, entry.description, entry.part_number),
                                         (1, "", ""))
                keys = [entry.key for entry in model.bom]
                self.assertEqual(len(keys), len(set(keys)))
                for designator, (x0, y0, x1, y1) in model.component_bounds.items():
                    self.assertTrue(x0 <= x1 and y0 <= y1, designator)
                project = sibling_project(path)
                for variant in (parse_prjpcb_variants(project)[1].values() if project else ()):
                    bom, _note = model.apply_variant(variant)
                    self.assertEqual(sum(e.quantity for e in bom),
                                     sum(e.quantity for e in model.bom))


if __name__ == "__main__":
    unittest.main()
