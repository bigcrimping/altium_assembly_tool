"""notes.py — Notes and issue flags on parts and BOM lines, shared by both UIs. No Qt imports.

A note is a text, a flag that says something is wrong, or both. population_state.py stores
them; the browser gets the looks and the size of the markers from the server.
"""
from __future__ import annotations

import html
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import NamedTuple

# Longest text, in UTF-16 units, which is how both UIs count what is typed. A longer one is
# refused, never cut.
MAX_NOTE = 500


class Style(NamedTuple):
    """The marker of a flag: a shape with a character in it, about 100 units across."""
    label: str
    mark: str
    color: str  # of the shape
    ink: str  # of the character and the edge
    path: str
    drop: int = 0  # how far below the middle the character is


# The marker of a note without a flag
PLAIN = Style("Note", "i", "#FFFFFF", "#000000", "M-50 0A50 50 0 1 0 50 0A50 50 0 1 0 -50 0Z")

# The flags, the least serious first. The colours are none of those that already mean
# something on the board (pcb_model.py), and stay apart for the colour-blind; the shape and
# the character differ too, so that nothing depends on the colour.
FLAGS: dict[str, Style] = {
    "substituted": Style("Substituted", "S", "#000000", "#FFFFFF",
                         "M-46 -46H46V46H-46Z"),
    "missing": Style("Missing / out of stock", "?", "#0072B2", "#FFFFFF",
                     "M0 -60L60 0L0 60L-60 0Z"),
    "rework": Style("Damaged / needs rework", "R", "#F0E442", "#000000",
                    "M0 -60L62 50H-62Z", 16),
    "problem": Style("Problem, do not ship", "!", "#882255", "#FFFFFF",
                     "M-22 -54H22L54 -22V22L22 54H-22L-54 22V-22Z"),
}
_SEVERITY = {"": 0, **{flag: i for i, flag in enumerate(FLAGS, 1)}}


def style(flag: str) -> Style:
    """The marker of a flag, or of a note without one (""). A flag this version does not
    know looks like a plain note, under its own name."""
    if not flag:
        return PLAIN
    return FLAGS.get(flag) or PLAIN._replace(label=flag)


def severity(flag: str) -> int:
    return _SEVERITY.get(flag, 1)


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class Note:
    flag: str = ""  # "" for none
    text: str = ""
    created: str | None = None
    updated: str | None = None
    extra: dict = field(default_factory=dict)  # keys of the file this version doesn't know

    def __bool__(self) -> bool:
        """Whether there is anything to show."""
        return bool(self.flag or self.text)

    @property
    def summary(self) -> str:
        """For example "Substituted: 4k99 instead of 5k1". Mirrored in web/app.js."""
        return ": ".join(filter(None, (self.flag and style(self.flag).label, self.text)))

    @property
    def words(self) -> list[str]:
        """What a search finds it by. Mirrored in web/app.js."""
        return self.summary.split()

    def changed(self, flag: str, text: str) -> "Note":
        """This note with another flag and text; ValueError if they won't do. Both empty
        clears it."""
        text = clean(text)
        if flag not in _SEVERITY and flag != self.flag:
            raise ValueError("there is no such flag")
        size = len(text.encode("utf-16-le")) // 2
        if size > MAX_NOTE:
            raise ValueError(f"the note is too long ({size} characters, the limit is {MAX_NOTE})")
        if (flag, text) == (self.flag, self.text):
            return self
        if not (flag or text):
            return Note(extra=self.extra)
        when = now()
        return replace(self, flag=flag, text=text, created=self.created or when, updated=when)

    def to_json(self) -> dict:
        if not self:
            return dict(self.extra)
        return {"flag": self.flag or None, "note": self.text,
                "created": self.created, "updated": self.updated, **self.extra}


def clean(text: str) -> str:
    """A note as it is stored: without surrounding space, and without characters that can't
    be shown or written to a file."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(c for c in text if c in "\n\t" or not (c < " " or "\x7f" <= c <= "\x9f"))
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace").strip()


def parse_note(data: object) -> Note:
    """A note of a state file. ValueError if it has the wrong shape. A text over the limit
    is kept: it is not worth losing the progress in the file for."""
    if not isinstance(data, dict):
        raise ValueError("a note must be an object")
    for key in ("flag", "note", "created", "updated"):
        if not (data.get(key) is None or isinstance(data[key], str)):
            raise ValueError(f'"{key}" of a note must be text')
    return Note(
        data.get("flag") or "", clean(data.get("note") or ""),
        data.get("created"), data.get("updated"),
        {k: v for k, v in data.items() if k not in ("flag", "note", "created", "updated")},
    )


def worst_flag(notes: Iterable[Note]) -> str | None:
    """The most serious flag of some notes ("" if none has one), or None without notes."""
    return max((n.flag for n in notes), key=severity, default=None)


def part_notes_of(designators: Iterable[str], notes: Mapping[str, Note]) -> list[tuple[str, Note]]:
    """(designator, note) of those parts that have one."""
    return [(d, notes[d]) for d in designators if d in notes]


_SHOWN = 10  # part notes listed in a tooltip


def row_tooltip(line: Note | None, parts: list[tuple[str, Note]]) -> str:
    """The notes of a BOM row, a paragraph each. Mirrored in web/app.js."""
    texts = [f"BOM line — {line.summary}"] if line else []
    texts += [f"{d} — {note.summary}" for d, note in parts[:_SHOWN]]
    if len(parts) > _SHOWN:
        texts.append(f"… and {len(parts) - _SHOWN} more")
    return "\n".join(texts)


def count_text(count: int, what: str = "issue") -> str:
    """For example "2 issues"."""
    return f"{count} {what}{'s' * (count != 1)}"


# ------------------------------------------------------------------ markers

def marker_svg(flag: str, x: float = 0, y: float = 0, scale: float = 1,
               mirrored: bool = False) -> str:
    """The marker of a flag, centred on a point. The font size is in the units of the shape:
    Qt rounds it to a whole number, so it can't be in those of a board (millimetres)."""
    s = style(flag)
    return (
        f'<g transform="translate({x:.4f} {y:.4f}) scale({-scale if mirrored else scale:.6f} {scale:.6f})">'
        f'<path d="{s.path}" fill="{s.color}" stroke="{s.ink}" stroke-width="9"/>'
        f'<text x="0" y="{25 + s.drop}" font-size="72" font-weight="bold" text-anchor="middle"'
        f' fill="{s.ink}" font-family="sans-serif">{html.escape(s.mark)}</text></g>'
    )


def icon_svg(flag: str) -> str:
    """The marker as a picture of its own."""
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="-68 -68 136 136">'
            f"{marker_svg(flag)}</svg>")
