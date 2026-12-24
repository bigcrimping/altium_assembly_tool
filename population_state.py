"""population_state.py — Tracks which parts have been placed, on each unit of a build, and
the notes made on the way.

A build is a batch of identical boards ("units"). It is saved as JSON:

    {"version": 2,
     "board": {"file": "main.PcbDoc", "sha256": "…"},
     "variant": "Low cost",
     "active_unit": "3f2a9c1e",
     "units": [{"id": "3f2a9c1e", "label": "Unit 1", "created": "2026-01-31T09:30:00Z",
                "updated": "2026-01-31T10:02:41Z", "placed": ["C1", "R1"],
                "parts": {"R12": {"flag": "rework", "note": "tombstoned",
                                  "created": "…", "updated": "…"}}}],
     "line_notes": [{"key": ["pn", "RC0402-10K", "10k", "10k", "R_0402"],
                     "flag": null, "note": "use reel B", "created": "…", "updated": "…"}]}

A unit's "parts" are the notes on its parts; "line_notes" those on BOM lines, for the whole
build. A line is known by BomEntry.key, which is the same in any order and variant. Both are
left out if there are none (see notes.py).

Keys this version does not know, at the top level or in a board, unit or note, are kept when
the file is saved again. The first format, {"placed": [...]}, is read as a build of one unit.
"""
from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from notes import Note, now as _now, parse_note

FORMAT_VERSION = 2


@dataclass
class _Unit:
    label: str
    # Random, so that a request or window left over from another build can't match it
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    placed: set[str] = field(default_factory=set)
    notes: dict[str, Note] = field(default_factory=dict)  # by designator
    created: str | None = None  # None: not known
    updated: str | None = None
    extra: dict = field(default_factory=dict)  # keys of the file this version doesn't know


class UnitProgress(NamedTuple):
    id: str
    label: str
    done: int  # parts placed or not fitted
    updated: str | None  # time of the last change, None if not known
    issues: int = 0  # flagged parts


class BoardCheck(NamedTuple):
    """How a loaded file fits the open board and project (see PopulationState.attach)."""
    variant: str  # the one to show
    board_changed: bool  # the file is for another version of the board, or another board
    warnings: list[str]


class PopulationState:
    """The units of a build. `placed`, `toggle` and `set_placed` are about the active one."""

    def __init__(self) -> None:
        self._unreadable: set[Path] = set()  # files a load failed on
        self.clear()

    def clear(self) -> None:
        """Start a new build of one unit."""
        self._set_units([_Unit("Unit 1", created=_now())])
        self._board: dict = {}  # "file", "sha256" and unknown keys
        self._extra: dict = {}
        self._line_notes: dict[tuple[str, ...], Note] = {}  # by BomEntry.key
        self._on_board: frozenset[str] | None = None  # the open board's parts, if known
        self.variant: str | None = None  # None: not known
        self._stored = False  # whether a file holds this build
        self.is_modified: bool = False

    def _set_units(self, units: list[_Unit], active: int = 0) -> None:
        self._units = units
        self._active = units[active]
        self._snapshot: frozenset[str] | None = None  # cached `placed`, None when out of date

    # ------------------------------------------------------------------ active unit

    @property
    def placed(self) -> frozenset[str]:
        """Immutable snapshot, shared between reads until the next change."""
        if self._snapshot is None:
            self._snapshot = frozenset(self._active.placed)
        return self._snapshot

    def unit_placed(self, unit_id: str) -> frozenset[str]:
        """The parts placed on any unit."""
        return frozenset(self._units[self._index(unit_id)].placed)

    def _placement_changed(self) -> None:
        self._snapshot = None
        self._active.updated = _now()
        self.is_modified = True

    def toggle(self, designator: str) -> bool:
        """Toggle placed state. Returns True if now placed."""
        placed = self._active.placed
        placed.symmetric_difference_update((designator,))
        self._placement_changed()
        return designator in placed

    def set_placed(self, designators: Iterable[str], placed: bool) -> None:
        """Mark several designators placed (or unplaced) as one change."""
        current = self._active.placed
        before = len(current)
        if placed:
            current.update(designators)
        else:
            current.difference_update(designators)
        if len(current) != before:
            self._placement_changed()

    # ------------------------------------------------------------------ notes

    @property
    def part_notes(self) -> dict[str, Note]:
        """The notes on parts of the active unit, by designator."""
        return self.unit_notes(self._active.id)

    def unit_notes(self, unit_id: str) -> dict[str, Note]:
        """The notes on parts of any unit, by designator."""
        return {d: note for d, note in self._units[self._index(unit_id)].notes.items() if note}

    @property
    def line_notes(self) -> dict[tuple[str, ...], Note]:
        """The notes on BOM lines, by BomEntry.key; also those of lines that the active
        variant does not have."""
        return {key: note for key, note in self._line_notes.items() if note}

    def set_part_note(self, designator: str, flag: str, text: str) -> None:
        """Note something about a part of the active unit; without flag and text, clear its
        note. ValueError if it won't do."""
        if _set_note(self._active.notes, designator, flag, text):
            self._active.updated = _now()
            self.is_modified = True

    def set_line_note(self, key: tuple[str, ...], flag: str, text: str) -> None:
        """Note something about a BOM line for the whole build, as set_part_note does."""
        if _set_note(self._line_notes, key, flag, text):
            self.is_modified = True

    # ------------------------------------------------------------------ units

    @property
    def active_unit(self) -> str:
        """Id of the active unit."""
        return self._active.id

    @property
    def active_label(self) -> str:
        return self._active.label

    def progress(self, parts: Sequence[str], dnp: frozenset[str]) -> list[UnitProgress]:
        """Each unit with how many of the BOM's parts are done on it, and how many parts of
        the board are flagged."""
        fitted = [d for d in parts if d not in dnp]
        not_fitted = len(parts) - len(fitted)
        return [
            UnitProgress(
                u.id, u.label, not_fitted + sum(d in u.placed for d in fitted), u.updated,
                sum(bool(note.flag) and (self._on_board is None or d in self._on_board)
                    for d, note in u.notes.items()),
            )
            for u in self._units
        ]

    def has_unit(self, unit_id: str) -> bool:
        return any(u.id == unit_id for u in self._units)

    def _index(self, unit_id: str) -> int:
        for i, unit in enumerate(self._units):
            if unit.id == unit_id:
                return i
        raise ValueError("no such unit")

    def _checked_label(self, label: str, unit: _Unit | None = None) -> str:
        label = " ".join(label.split())
        if not label:
            raise ValueError("a unit needs a name")
        if any(u is not unit and u.label.casefold() == label.casefold() for u in self._units):
            raise ValueError(f"there already is a unit called {label}")
        return label

    def next_label(self) -> str:
        """Name suggested for a new unit."""
        taken = {u.label.casefold() for u in self._units}
        n = len(self._units) + 1
        while f"unit {n}" in taken:
            n += 1
        return f"Unit {n}"

    def add_unit(self, label: str | None = None) -> None:
        """Add an empty unit and make it the active one. ValueError if the name won't do."""
        label = self._checked_label(self.next_label() if label is None else label)
        self._set_units([*self._units, _Unit(label, created=_now())], -1)
        self.is_modified = True

    def rename_unit(self, unit_id: str, label: str) -> None:
        unit = self._units[self._index(unit_id)]
        label = self._checked_label(label, unit)
        if label != unit.label:
            unit.label = label
            unit.updated = _now()
            self.is_modified = True

    def delete_unit(self, unit_id: str) -> None:
        """Delete a unit. If it was active, the one after it, or else the last, becomes so."""
        i = self._index(unit_id)
        if len(self._units) == 1:
            raise ValueError("the last unit cannot be deleted")
        units = self._units[:i] + self._units[i + 1:]
        active = min(i, len(units) - 1) if self._units[i] is self._active \
            else units.index(self._active)
        self._set_units(units, active)
        self.is_modified = True

    def select_unit(self, unit_id: str) -> None:
        """Make a unit active. Not a change to save by itself: it alters no progress."""
        self._set_units(self._units, self._index(unit_id))

    # ------------------------------------------------------------------ board and variant

    def set_variant(self, name: str) -> None:
        """The user picked another variant: a change to save, once a build has begun."""
        if name != self.variant:
            self.variant = name
            if self._stored:
                self.is_modified = True

    def set_board(self, file: str, sha256: str) -> None:
        """Make this the progress of the given board file."""
        self._board.update(file=file, sha256=sha256)

    def attach(self, file: str, sha256: str, designators: frozenset[str],
               variants: Sequence[str], selected: str) -> BoardCheck:
        """Bring a new or just loaded build together with the open board and project.

        It becomes the progress of that board, unless it is recorded as that of a different
        file: then it keeps its old identity, so that it is reported again next time, until
        set_board() is called. variants: those of the project, or a single one if no project
        is loaded; selected: the one to use if the build has none of its own."""
        self._on_board = designators
        warnings: list[str] = []
        saved_for, saved_hash = self._board.get("file"), self._board.get("sha256")
        changed = bool(saved_hash) and saved_hash.lower() != sha256.lower()
        if not changed:
            self.set_board(file, sha256)
        elif saved_for and saved_for.lower() != file.lower():
            warnings.append(f"This progress was saved for a different board file, {saved_for}.")
        else:
            warnings.append("The board file has changed since this progress was saved.")

        for what, parts in (("marked placed", (u.placed for u in self._units)),
                            ("with a note", (self.unit_notes(u.id) for u in self._units))):
            gone = sorted(set().union(*parts) - designators)
            if gone:
                shown = ", ".join(gone[:10]) + (" …" if len(gone) > 10 else "")
                warnings.append(f"{len(gone)} part(s) {what} are not on this board: {shown}.")

        if self.variant in variants:
            selected = self.variant
        else:
            if self.variant:
                warnings.append(
                    f"This progress was saved for the variant {self.variant}, which is not in "
                    f"the loaded project: showing {selected} instead."
                    if len(variants) > 1 else
                    f"This progress was saved for the variant {self.variant}, but its project "
                    "is not loaded: parts it leaves out or swaps are not shown."
                )
            if len(variants) > 1:  # else keep what the file says for when there is a project
                self.variant = selected
        return BoardCheck(selected, changed, warnings)

    # ------------------------------------------------------------------ file

    def to_json(self) -> str:
        """The contents of a state file."""
        return json.dumps({
            "version": FORMAT_VERSION,
            "board": self._board,
            "variant": self.variant,
            "active_unit": self._active.id,
            "units": [
                {
                    "id": u.id,
                    "label": u.label,
                    "created": u.created,
                    "updated": u.updated,
                    "placed": sorted(u.placed),
                    **({"parts": {d: u.notes[d].to_json() for d in sorted(u.notes)}}
                       if u.notes else {}),
                    **u.extra,
                }
                for u in self._units
            ],
            **({"line_notes": [{"key": list(key), **note.to_json()}
                               for key, note in sorted(self._line_notes.items())]}
               if self._line_notes else {}),
            **self._extra,
        }, indent=2)

    def save(self, path: Path) -> None:
        """Write atomically: an interrupted or failed save leaves the old file intact.
        A file that could not be loaded is kept as a backup instead of overwritten."""
        text = self.to_json()
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            if path in self._unreadable:
                if path.exists():
                    set_aside(path)
                self._unreadable.discard(path)
            os.replace(tmp, path)
        except BaseException:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass  # don't mask the original error
            raise
        self._stored = True
        self.is_modified = False

    def load(self, path: Path) -> None:
        """Raises OSError/ValueError on failure, leaving the current state untouched.
        Follow it with attach()."""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            units, active, board, variant, line_notes, extra = _parse(data)
        except FileNotFoundError:
            raise
        except (OSError, ValueError):
            self._unreadable.add(path)
            raise
        self._unreadable.discard(path)
        self._set_units(units, active)
        self._board = board
        self._line_notes = line_notes
        self._on_board = None  # until attach()
        self._extra = extra
        self.variant = variant
        self._stored = True
        self.is_modified = False


def set_aside(path: Path) -> Path:
    """Rename a state file to <name>.bak.json (.bak2.json, … if taken). Returns the new path."""
    n = 1
    while True:
        backup = path.with_name(f"{path.stem}.bak{n if n > 1 else ''}.json")
        if not backup.exists():
            path.rename(backup)
            return backup
        n += 1


def _set_note(notes: dict, key: object, flag: str, text: str) -> bool:
    """Change, add or clear a note. Returns whether that made a difference."""
    old = notes.get(key, Note())
    new = old.changed(flag, text)
    if new is old:
        return False
    if new or new.extra:
        notes[key] = new
    else:
        del notes[key]
    return True


def _parse(data: object) -> tuple[list[_Unit], int, dict, str | None,
                                  dict[tuple[str, ...], Note], dict]:
    """(units, index of the active one, board, variant, line notes, unknown keys) of a state
    file's contents. ValueError if they have the wrong shape."""
    def need(ok: bool, what: str) -> None:
        if not ok:
            raise ValueError(f"Not a population state file ({what})")

    def text_or_none(where: dict, key: str) -> str | None:
        need(where.get(key) is None or isinstance(where[key], str), f'"{key}" must be text')
        return where.get(key)

    def placed_in(where: dict) -> set[str]:
        placed = where.get("placed")
        need(isinstance(placed, list) and all(isinstance(d, str) for d in placed),
             'expected "placed": [designators]')
        return set(placed)

    def note_in(value: object) -> Note:
        try:
            return parse_note(value)
        except ValueError as exc:
            raise ValueError(f"Not a population state file ({exc})") from None

    need(isinstance(data, dict), "expected an object")
    version = data.get("version", FORMAT_VERSION if "units" in data else 1)
    need(type(version) is int and version >= 1, '"version" must be a number')
    if version > FORMAT_VERSION:
        raise ValueError(f"Saved by a newer version of this program (format {version})")
    known = {"version", "board", "variant", "active_unit", "units", "line_notes"}
    line_notes: dict[tuple[str, ...], Note] = {}
    rows = data.get("line_notes", [])
    need(isinstance(rows, list), '"line_notes" must be a list')
    for row in rows:
        key = row.get("key") if isinstance(row, dict) else None
        need(isinstance(key, list) and bool(key) and all(isinstance(k, str) for k in key),
             'a line note needs a "key" of texts')
        need(tuple(key) not in line_notes, "two notes on the same BOM line")
        line_notes[tuple(key)] = note_in({k: v for k, v in row.items() if k != "key"})
    if version == 1:
        extra = {k: v for k, v in data.items() if k not in known | {"placed"}}
        return [_Unit("Unit 1", placed=placed_in(data))], 0, {}, None, line_notes, extra

    board = data.get("board")
    need(board is None or isinstance(board, dict), '"board" must be an object')
    board = dict(board or {})
    text_or_none(board, "file")
    text_or_none(board, "sha256")
    rows = data.get("units")
    need(isinstance(rows, list) and bool(rows), 'expected "units": [units]')
    units: list[_Unit] = []
    for row in rows:
        need(isinstance(row, dict), "a unit must be an object")
        for key in ("id", "label"):
            need(isinstance(row.get(key), str) and bool(row[key].strip()),
                 f'a unit needs a text "{key}"')
        parts = row.get("parts", {})
        need(isinstance(parts, dict), '"parts" of a unit must be an object')
        units.append(_Unit(
            label=row["label"],
            id=row["id"],
            placed=placed_in(row),
            notes={d: note_in(part) for d, part in parts.items()},
            created=text_or_none(row, "created"),
            updated=text_or_none(row, "updated"),
            extra={k: v for k, v in row.items()
                   if k not in ("id", "label", "placed", "parts", "created", "updated")},
        ))
    ids = [u.id for u in units]
    need(len(set(ids)) == len(ids), "two units have the same id")
    active = data.get("active_unit", ids[0])
    need(active in ids, '"active_unit" is not the id of a unit')
    extra = {k: v for k, v in data.items() if k not in known}
    return units, ids.index(active), board, text_or_none(data, "variant"), line_notes, extra
