"""Progress files, the units of a build, and notes."""
from __future__ import annotations

import json
import unittest
from unittest import mock

import support
from fixtures import component, make_bom
from notes import FLAGS, MAX_NOTE, Note, clean, marker_svg, parse_note, row_tooltip, severity, style, worst_flag
from population_state import PopulationState

UNIT = {"id": "aaaa", "label": "Unit 1", "placed": ["C1"]}
V2 = {"version": 2, "board": {"file": "a.PcbDoc", "sha256": "AB"}, "variant": "Low cost",
      "active_unit": "bbbb",
      "units": [{**UNIT, "created": None, "updated": "2026-01-31T10:02:41Z",
                 "parts": {"R1": {"flag": "rework", "note": "tombstoned", "created": None,
                                  "updated": None}}},
                {"id": "bbbb", "label": "Unit 2", "placed": []}],
      "line_notes": [{"key": ["pn", "X", "10k", "10k", "0603"], "flag": None, "note": "reel B"}]}


class Files(support.TempDirTest):
    def setUp(self):
        super().setUp()
        self.path = self.dir / "board.popstate.json"

    def write(self, data) -> None:
        self.path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")

    def load(self, data) -> PopulationState:
        self.write(data)
        state = PopulationState()
        state.load(self.path)
        return state

    def files(self) -> list[str]:
        return sorted(p.name for p in self.dir.iterdir())

    def test_first_format(self):
        state = self.load({"placed": ["C1", "R2"], "mine": 1})
        self.assertEqual(state.placed, {"C1", "R2"})
        self.assertEqual(state.active_label, "Unit 1")
        self.assertFalse(state.is_modified)
        state.save(self.path)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual((saved["version"], saved["mine"]), (2, 1))
        self.assertEqual(saved["units"][0]["placed"], ["C1", "R2"])

    def test_second_format(self):
        state = self.load(V2)
        self.assertEqual((state.active_label, state.variant), ("Unit 2", "Low cost"))
        self.assertEqual(state.placed, frozenset())
        self.assertEqual(state.unit_placed("aaaa"), {"C1"})
        self.assertEqual(state.unit_notes("aaaa")["R1"].summary,
                         "Damaged / needs rework: tombstoned")
        self.assertEqual(state.line_notes[("pn", "X", "10k", "10k", "0603")].text, "reel B")

    def test_round_trip_keeps_keys_of_later_versions(self):
        data = json.loads(json.dumps(V2))
        data["later"] = data["board"]["later"] = data["units"][0]["later"] = [1]
        data["units"][0]["parts"]["R1"]["later"] = data["line_notes"][0]["later"] = [1]
        state = self.load(data)
        state.set_placed(["R9"], True)
        state.save(self.path)
        text = self.path.read_text(encoding="utf-8")
        self.assertEqual(text.count('"later"'), 5)
        again = PopulationState()
        again.load(self.path)
        self.assertEqual(again.to_json(), text)

    def test_malformed_files_are_refused(self):
        for name, data in {
            "not JSON": "{", "a list": [], "no units": {"units": []}, "text": '"x"',
            "placed": {"placed": "R1"}, "placed numbers": {"placed": [1]},
            "newer": {"version": 3}, "version": {"version": "2", "units": [UNIT]},
            "true": {"version": True, "placed": []},
            "unit": {"units": [1]}, "label": {"units": [{**UNIT, "label": " "}]},
            "ids": {"units": [UNIT, UNIT]}, "active": {"units": [UNIT], "active_unit": "x"},
            "board": {"units": [UNIT], "board": 1},
            "note": {"units": [{**UNIT, "parts": {"R1": "x"}}]},
            "note text": {"units": [{**UNIT, "parts": {"R1": {"note": 1}}}]},
            "line key": {"units": [UNIT], "line_notes": [{"key": [], "note": "x"}]},
            "line twice": {"units": [UNIT], "line_notes": [{"key": ["a"]}, {"key": ["a"]}]},
        }.items():
            with self.subTest(name):
                self.write(data)
                state = PopulationState()
                state.toggle("R1")
                with self.assertRaises(ValueError):
                    state.load(self.path)
                self.assertEqual(state.placed, {"R1"})  # as it was

    def test_a_file_that_could_not_be_read_is_kept(self):
        """The first change used to overwrite it."""
        self.write("{broken")
        state = PopulationState()
        with self.assertRaises(ValueError):
            state.load(self.path)
        state.toggle("R1")
        state.save(self.path)
        state.save(self.path)
        self.assertEqual(self.files(), ["board.popstate.bak.json", "board.popstate.json"])
        self.assertEqual((self.dir / "board.popstate.bak.json").read_text(encoding="utf-8"),
                         "{broken")

    def test_a_failed_save_leaves_the_old_file(self):
        """It used to be truncated first."""
        self.write(V2)
        before = self.path.read_bytes()
        state = PopulationState()
        state.toggle("R1")
        for failing in ("os.replace", "os.fsync"):
            with self.subTest(failing), \
                    mock.patch(f"population_state.{failing}", side_effect=OSError("disk full")), \
                    self.assertRaises(OSError):
                state.save(self.path)
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(self.files(), ["board.popstate.json"])
            self.assertTrue(state.is_modified)


class Units(unittest.TestCase):
    def setUp(self):
        self.state = PopulationState()

    def test_placing(self):
        state = self.state
        self.assertTrue(state.toggle("R1"))
        snapshot = state.placed
        state.set_placed(["R1", "R2"], True)
        self.assertEqual((snapshot, state.placed), ({"R1"}, {"R1", "R2"}))
        self.assertFalse(state.toggle("R1"))
        state.is_modified = False
        state.set_placed(["R2"], True)
        self.assertFalse(state.is_modified)

    def test_each_unit_has_its_own_parts(self):
        first = self.state.active_unit
        self.state.toggle("R1")
        self.state.add_unit()
        self.assertEqual((self.state.active_label, self.state.placed), ("Unit 2", frozenset()))
        self.state.set_placed(["R1", "R2"], True)
        self.assertEqual([(u.label, u.done) for u in
                          self.state.progress(["R1", "R2", "R3", "R4"], frozenset({"R3"}))],
                         [("Unit 1", 2), ("Unit 2", 3)])
        self.state.select_unit(first)
        self.assertEqual(self.state.placed, {"R1"})

    def test_names(self):
        self.state.add_unit("  Proto   A ")
        self.assertEqual(self.state.active_label, "Proto A")
        for name in ("proto a", " ", "UNIT 1"):
            with self.subTest(name), self.assertRaises(ValueError):
                self.state.add_unit(name)
        self.state.rename_unit(self.state.active_unit, "PROTO A")  # its own name
        self.state.add_unit("Unit 4")
        self.assertEqual(self.state.next_label(), "Unit 5")

    def test_delete(self):
        ids = [self.state.active_unit]
        for _ in range(2):
            self.state.add_unit()
            ids.append(self.state.active_unit)
        self.state.select_unit(ids[1])
        self.state.delete_unit(ids[0])
        self.assertEqual(self.state.active_unit, ids[1])
        self.state.delete_unit(ids[1])
        self.assertEqual(self.state.active_unit, ids[2])
        with self.assertRaises(ValueError):
            self.state.delete_unit(ids[2])
        with self.assertRaises(ValueError):
            self.state.select_unit(ids[0])


class Attach(unittest.TestCase):
    """Progress meets the board and project that are open."""

    def attach(self, state, file="a.PcbDoc", sha="1", parts=("R1", "R2"),
               variants=("[No Variations]", "A", "B"), selected="A"):
        return state.attach(file, sha, frozenset(parts), variants, selected)

    def test_same_board(self):
        state = PopulationState()
        self.assertEqual(self.attach(state), ("A", False, []))
        self.assertEqual(self.attach(state, selected="B"), ("A", False, []))

    def test_another_version_of_the_board_until_it_is_accepted(self):
        state = PopulationState()
        self.attach(state)
        for _ in range(2):
            check = self.attach(state, sha="2")
            self.assertTrue(check.board_changed)
            self.assertIn("has changed since", check.warnings[0])
        self.assertIn("different board file, a.PcbDoc",
                      self.attach(state, file="b.PcbDoc", sha="2").warnings[0])
        state.set_board("a.PcbDoc", "2")
        self.assertEqual(self.attach(state, sha="2"), ("A", False, []))

    def test_parts_that_are_gone(self):
        state = PopulationState()
        state.set_placed(["R1", "X1"], True)
        state.set_part_note("X2", "problem", "")
        self.assertEqual(self.attach(state).warnings,
                         ["1 part(s) marked placed are not on this board: X1.",
                          "1 part(s) with a note are not on this board: X2."])
        self.assertEqual(state.progress(["R1", "R2"], frozenset())[0].issues, 0)

    def test_variant_without_its_project(self):
        """It is remembered for when the project is there."""
        state = PopulationState()
        self.attach(state)
        check = self.attach(state, variants=("[No Variations]",), selected="[No Variations]")
        self.assertEqual(check.variant, "[No Variations]")
        self.assertIn("its project is not loaded", check.warnings[0])
        self.assertEqual(self.attach(state, selected="B").variant, "A")

    def test_variant_that_is_gone(self):
        state = PopulationState()
        self.attach(state)
        check = self.attach(state, variants=("[No Variations]", "B"), selected="B")
        self.assertEqual(check.variant, "B")
        self.assertIn("showing B instead", check.warnings[0])


class Notes(unittest.TestCase):
    def test_set_and_clear(self):
        state = PopulationState()
        state.set_part_note("R1", "problem", " bad\r\njoint\x00 ")
        self.assertEqual(state.part_notes["R1"].text, "bad\njoint")
        self.assertTrue(state.is_modified)
        state.is_modified = False
        state.set_part_note("R1", "problem", "bad\njoint")
        self.assertFalse(state.is_modified)
        state.set_part_note("R1", "", "")
        self.assertEqual(state.part_notes, {})
        self.assertNotIn("parts", json.loads(state.to_json())["units"][0])

    def test_line_notes_are_for_every_unit_and_variant(self):
        entry = make_bom(component("R1", description="Resistor"))[0]
        state = PopulationState()
        state.set_line_note(entry.key, "substituted", "")
        state.add_unit()
        self.assertEqual(state.line_notes[("desc", "Resistor", "", "0603")].flag, "substituted")
        self.assertEqual(state.part_notes, {})

    def test_limits(self):
        note = Note().changed("", "x" * MAX_NOTE)
        self.assertEqual(len(note.text), MAX_NOTE)
        for flag, text in (("", "x" * (MAX_NOTE + 1)), ("", "\U0001F600" * (MAX_NOTE // 2 + 1)),
                           ("nonsense", "")):
            with self.subTest(flag=flag, size=len(text)), self.assertRaises(ValueError):
                Note().changed(flag, text)
        self.assertEqual(clean("\ud83d"), "\ufffd")  # half of a character

    def test_flags_of_later_versions_are_kept(self):
        note = parse_note({"flag": "later", "note": "x"})
        self.assertEqual(note.changed("later", "y").summary, "later: y")
        self.assertEqual(style("later").mark, style("").mark)

    def test_worst_flag(self):
        self.assertEqual(worst_flag([Note("missing"), Note("problem"), Note(text="x")]), "problem")
        self.assertIsNone(worst_flag([]))
        self.assertEqual(sorted(["problem", "", *FLAGS], key=severity)[0], "")

    def test_tooltip_is_cut_short(self):
        lines = row_tooltip(Note(text="all"), [(f"R{i}", Note("missing")) for i in range(13)])
        self.assertEqual(len(lines.split("\n")), 12)
        self.assertTrue(lines.endswith("… and 3 more"))

    def test_marker_text_size_is_a_whole_number(self):
        """Qt rounds it, to nothing if it is in millimetres."""
        self.assertIn('font-size="72"', marker_svg("problem", 1, 2, 0.01))


if __name__ == "__main__":
    unittest.main()
