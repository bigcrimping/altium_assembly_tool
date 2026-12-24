"""
pcb_model.py — Pure data layer: PCB loading, BOM grouping, assembly variants of a .PrjPcb,
and the SVG layers of the board for the screen and for paper.
No Qt imports. All altium_monkey interaction lives here.
"""
from __future__ import annotations

import codecs
import hashlib
import html
import json
import math
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import quote

from notes import marker_svg

SVG_NS = "http://www.w3.org/2000/svg"
_MIL_TO_MM = 0.0254

ET.register_namespace("", SVG_NS)

# Colour-blind-safe palette (Okabe-Ito). Shared by the board highlight + status
# markers so top/bottom, placed, and DNP stay distinguishable for all viewers.
# The web UI mirrors these values in web/app.js.
SELECT_HIGHLIGHT_COLOR = "#56B4E9"  # sky blue — the selected BOM row's components
PLACED_MARKER_COLOR    = "#009E73"  # bluish green — placed
DNP_MARKER_COLOR       = "#D55E00"  # vermillion — DNP / no-fit
SEARCH_HIGHLIGHT_COLOR = "#CC79A7"  # reddish purple — parts matching the search box

# Labels are left off a search highlight of more parts than this: they would be
# unreadable, and slow to draw.
SEARCH_LABEL_LIMIT = 150

# Colours on paper, where a printed board is light
_PAPER_PART_COLOR = "#dcdcdc"
_PAPER_PIN1_COLOR = "#bdbdbd"
_PAPER_LINE_COLOR = "#707070"  # board outline and other mechanical lines

NO_COMMENT = "(No Comment)"

# ComponentKind values to exclude from assembly BOM
_BOM_EXCLUDE_KIND_VALUES = frozenset({1, 2, 4, 5})

# Anchor data for PCB files where channel routing room definitions are missing.
# Altium stores component positions in sub-sheet template coordinates when the
# room definition for a channel block has been deleted. Without a stored room
# position, the only way to recover the correct placement is from a known
# reference component whose correct board position is known externally.
# Anchors now come from a <board stem>.anchors.json next to the board (see
# _load_channel_routing_anchors). This dict is legacy: it is only consulted for
# boards without that file. Don't add entries.
# Format: board_filename → {designator: (x_mm_from_board_origin, y_mm_from_board_origin)}
_CHANNEL_ROUTING_ANCHORS: dict[str, dict[str, tuple[float, float]]] = {
    "Oven_controller.PcbDoc": {"U2": (13.329, 94.066)},
}


@dataclass(frozen=True)
class PartOverride:
    """What an assembly variant changes about one fitted part (see parse_prjpcb_variants)."""
    designator: str
    unique_id: str = ""  # the part's UniqueId path, which outlives re-annotation
    alternate: bool = False  # a different part is fitted, not just other parameters
    part: str = ""  # name of the alternate part
    footprint: str = ""  # footprint of the alternate part, "" if the same or not given
    params: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Variant:
    """An assembly variant as the project file has it. Designators in it can be out of
    date: PcbModel.dnp_parts and apply_variant match it to the parts on a board."""
    dnp: frozenset[str] = frozenset()  # designators as written in the not-fitted rows
    overrides: tuple[PartOverride, ...] = ()
    # (designator, UniqueId or "") of each not-fitted row
    dnp_ids: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Substitute:
    """How a part fitted under a variant differs from the base design."""
    alternate: bool
    base_name: str
    base_part_number: str
    base_description: str
    base_footprint: str
    footprint: str
    changes: tuple[str, ...]  # "Value: 10k → 4k7"

    @property
    def summary(self) -> str:
        if self.alternate:
            return f"alternate for {self.base_name}"
        return f"parameters changed from {self.base_name}: {', '.join(self.changes)}"

    @property
    def footprint_note(self) -> str:
        if self.footprint == self.base_footprint:
            return ""
        return f"footprint differs in this variant: {self.base_footprint} → {self.footprint}"

    @property
    def details(self) -> str:
        """The base part in full, for the details card."""
        base = [self.base_name]
        if self.base_part_number and self.base_part_number != self.base_name:
            base.append(self.base_part_number)
        if self.base_description and self.base_description != self.base_name:
            base.append(self.base_description)
        text = f"{'Alternate for' if self.alternate else 'Changed from'} {' — '.join(base)}"
        return text if self.alternate else f"{text} ({', '.join(self.changes)})"


@dataclass(frozen=True)
class _Part:
    """One component as the BOM groups it."""
    comp: object
    designator: str
    layer: str
    params: dict[str, object]
    part_number: str
    comment: str
    value: str
    footprint: str
    description: str
    extra: frozenset[str]
    substitute: Substitute | None = None

    @property
    def key(self) -> tuple[str, ...]:
        # Group by Part Number + Comment + Value + Footprint, or Comment + Value + Footprint.
        # Comment and Value are always included because the part number may be a generic
        # library ref (and the Comment a generic name) shared by many values.
        if self.part_number:
            return ("pn", self.part_number, self.comment, self.value, self.footprint)
        if self.comment:
            return ("comment", self.comment, self.value, self.footprint)
        if self.description:
            return ("desc", self.description, self.value, self.footprint)
        return ("desig", self.designator, self.footprint)

    @property
    def name(self) -> str:
        return self.comment or self.part_number or self.description or NO_COMMENT


@dataclass
class BomEntry:
    comment: str
    quantity: int
    designators: list[str]
    description: str = ""
    part_number: str = ""
    extra_text: str = ""
    designator_layers: dict[str, str] = field(default_factory=dict)
    top_refs: list[str] = field(default_factory=list)
    bot_refs: list[str] = field(default_factory=list)
    footprint: str = ""
    key: tuple[str, ...] = ()  # what the parts were grouped by; unique in a BOM
    # Parts of this row that the active variant changes
    substitutes: dict[str, Substitute] = field(default_factory=dict)

    @property
    def variant_badge(self) -> str:
        """Marks a row holding alternate parts ("ALT") or changed parameters ("VAR")."""
        if any(s.alternate for s in self.substitutes.values()):
            return "ALT"
        return "VAR" if self.substitutes else ""

    @property
    def variant_note(self) -> str:
        """What the variant changes in this row, one line per change, or ""."""
        refs: dict[str, list[str]] = {}
        for desig in self.designators:
            sub = self.substitutes.get(desig)
            if sub is not None:
                refs.setdefault(f"Variant: {sub.summary}", []).append(desig)
                if sub.footprint_note:
                    note = sub.footprint_note
                    refs.setdefault(note[0].upper() + note[1:], []).append(desig)
        return "\n".join(f"{note} ({', '.join(ds)})" for note, ds in refs.items())

    def distributor_links(self) -> list[tuple[str, str]]:
        """(name, search URL) per distributor, or [] without a part number or comment.
        Mirrored in web/app.js."""
        term = self.part_number or (self.comment if self.comment != NO_COMMENT else "")
        if not term:
            return []
        return [(name, base + quote(term, safe="")) for name, base in _DISTRIBUTORS]


_DISTRIBUTORS = (
    ("Digi-Key", "https://www.digikey.com/en/products/result?keywords="),
    ("Mouser", "https://www.mouser.com/c/?q="),
    ("LCSC", "https://www.lcsc.com/search?q="),
    ("Octopart", "https://octopart.com/search?q="),
)


class PcbModel:
    """
    Loads an Altium .PcbDoc file and provides BOM data + SVG rendering.

    Raises on load errors — the UI layer catches and shows dialogs.

    The processed SVG is parsed once at load time and the ElementTree root is kept.
    The desktop viewer draws it as a stack of SVG layers sharing one viewBox: the
    whole board (board_layer_svg), the selected parts and whatever overlaps them
    (selection_layer), and placed/DNP markers + labels (marker_layer_svg). Only the
    small upper layers change as the user works.
    """

    def __init__(self) -> None:
        self._pcbdoc = None
        self._parts: list[_Part] = []
        self._bom: list[BomEntry] = []  # of the base design, without a variant
        self._base_svg: str = ""
        self.filepath: Path | None = None
        self.file_hash: str = ""  # SHA-256 of the file, by which saved progress knows its board
        self.warnings: list[str] = []  # non-fatal problems found while loading
        self._component_svg_bounds: dict[str, tuple[float, float, float, float]] = {}
        self._viewbox: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
        self._root: ET.Element | None = None
        # designator → per-instance bboxes (one per data-component-uid)
        self._instance_bounds: dict[str, list[tuple[float, float, float, float]]] = {}
        self._hidden_by_side: dict[str, frozenset[str]] = {}
        self._other_sides: dict[str, str] = {}  # designator → side, of parts not in the BOM
        self._layer_index: _LayerIndex | None = None  # built on the first desktop draw

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @classmethod
    def load(cls, path: Path | str, *, progress=None) -> "PcbModel":
        """Load a .PcbDoc and return a ready PcbModel.

        progress: optional callable(percent: int, message: str) called at each stage.
        """
        def report(pct: int, msg: str) -> None:
            if progress:
                progress(pct, msg)

        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"File not found: {path}")

        model = cls()
        model.filepath = path
        ext = path.suffix.lower()

        model.file_hash = hashlib.sha256(path.read_bytes()).hexdigest()

        report(5, "Parsing PCB file…")
        if ext == ".pcbdoc":
            from altium_monkey import AltiumPcbDoc
            model._pcbdoc = AltiumPcbDoc.from_file(str(path))
        else:
            raise ValueError(f"Unsupported file type: {path.suffix!r}. Expected .PcbDoc")

        report(15, "Building component data…")
        model._build_bom()

        model._render_base_svg(report)

        report(100, "Done")
        return model

    @property
    def bom(self) -> list[BomEntry]:
        return self._bom

    @property
    def designators(self) -> frozenset[str]:
        """Every part on the board, including those left out of the BOM."""
        return frozenset(part.designator for part in self._parts) | self.component_bounds.keys()

    def find_designator(self, text: str) -> str | None:
        """The part on the board whose designator is the text, whatever its case and the spaces
        around it. One written exactly like the text comes before others that differ in case."""
        wanted = text.strip()
        if not wanted:
            return None
        designators = self.designators
        if wanted in designators:
            return wanted
        return min((d for d in designators if d.strip().lower() == wanted.lower()), default=None)

    def designator_side(self, designator: str) -> str | None:
        """The side a part is on, "TOP" or "BOTTOM", also for one that is not in the BOM. None if
        the board does not say. Of parts that share a designator, the last one counts, as in
        the BOM."""
        for side, others in (("TOP", "BOTTOM"), ("BOTTOM", "TOP")):
            if designator in self.hidden_designators_for_side(others):
                return side
        return self._other_sides.get(designator)

    def instance_bounds(self, designator: str) -> list[tuple[float, float, float, float]]:
        """The extent of each part with this designator: a board can have several."""
        return self._instance_bounds.get(designator, [])

    def _find_parts(self, rows: Iterable[tuple[str, str]]) -> list[list[int]]:
        """Indexes in _parts of the part each (designator, UniqueId) of a variant is for.

        Altium goes by UniqueId: the designator is out of date after a re-annotation, or
        never was a real one ("C?"). If several parts share the UniqueId (repeated
        channels), it can't tell them apart, so the row is for the designator it names."""
        by_uid: dict[str, list[int]] = defaultdict(list)
        by_desig: dict[str, list[int]] = defaultdict(list)
        for i, part in enumerate(self._parts):
            by_uid[str(getattr(part.comp, "source_unique_id", "") or "").upper()].append(i)
            by_desig[part.designator].append(i)
        found = []
        for designator, unique_id in rows:
            same_uid = by_uid.get(unique_id.upper(), []) if unique_id else []
            found.append(same_uid if len(same_uid) == 1 else by_desig.get(designator, []))
        return found

    def dnp_parts(self, variant: Variant) -> frozenset[str]:
        """Designators of the parts a variant does not fit. A row that matches no part
        on this board keeps the designator it was written with."""
        dnp = set(variant.dnp) - {designator for designator, _uid in variant.dnp_ids}
        for (designator, _uid), found in zip(variant.dnp_ids, self._find_parts(variant.dnp_ids)):
            dnp.update([self._parts[i].designator for i in found] or [designator])
        return frozenset(dnp)

    def apply_variant(self, variant: Variant) -> tuple[list[BomEntry], str]:
        """The BOM as fitted under a variant, and a status note on its substitutions and
        whatever of it could not be applied ("" if there is neither).

        This is the base BOM itself (the same list) if the variant substitutes nothing.
        Parts it does not fit stay in their base row, marked by dnp_parts.
        """
        dnp = self.dnp_parts(variant)
        parts = list(self._parts)
        missing: list[str] = []
        rows = [(override.designator, override.unique_id) for override in variant.overrides]
        for override, found in zip(variant.overrides, self._find_parts(rows)):
            if not found and override.designator not in dnp:
                missing.append(override.designator)
            for i in found:
                if self._parts[i].designator not in dnp:
                    parts[i] = _substitute(self._parts[i], override)

        count = sum(part.substitute is not None for part in parts)
        notes = [f"{count} substituted part(s)"] if count else []
        if missing:
            notes.append(f"WARNING: variant changes not applied to {', '.join(missing)}"
                         " (not in the BOM)")
        lost = sorted(dnp - self.designators)
        if lost:
            notes.append(f"WARNING: variant leaves out {', '.join(lost)}, not found on this board")
        return (_group_parts(parts) if count else self._bom), "  |  ".join(notes)

    @property
    def base_svg(self) -> str:
        return self._base_svg

    @property
    def board_name(self) -> str:
        return self.filepath.name if self.filepath else ""

    def hidden_designators_for_side(self, view_side: str) -> frozenset[str]:
        """Return designators that should be hidden for the given view side (TOP or BOTTOM)."""
        cached = self._hidden_by_side.get(view_side)
        if cached is not None:
            return cached
        if view_side == "BOTH":
            result: frozenset[str] = frozenset()
        else:
            result = frozenset(
                d
                for entry in self._bom
                for d in (entry.bot_refs if view_side == "TOP" else entry.top_refs)
            )
        self._hidden_by_side[view_side] = result
        return result

    @property
    def viewbox(self) -> tuple[float, float, float, float]:
        """SVG viewBox as (x, y, width, height)."""
        return self._viewbox

    @property
    def viewbox_origin(self) -> tuple[float, float]:
        return (self._viewbox[0], self._viewbox[1])

    @property
    def component_bounds(self) -> dict[str, tuple[float, float, float, float]]:
        return self._component_svg_bounds

    def component_at_svg(
        self,
        x: float,
        y: float,
        exclude: set[str] | None = None,
        allowed: set[str] | None = None,
    ) -> str | None:
        """Return the designator whose bounding box contains (x, y).

        Hit-testing uses per-instance boxes, not the per-designator union box: a
        designator with two spatially-separated instances (e.g. duplicate refs
        from channel routing) has a union box spanning the gap between them, which
        would otherwise swallow clicks on unrelated parts sitting in that gap.
        When several instance boxes contain the point, the smallest-area one wins
        so overlapping parts resolve to the tighter, more specific hit.

        allowed: if given, only these designators are considered (takes priority over exclude).
        exclude: designators to skip when allowed is None.
        """
        best_desig: str | None = None
        best_area: float | None = None
        for desig, boxes in self._instance_bounds.items():
            if allowed is not None:
                if desig not in allowed:
                    continue
            elif exclude and desig in exclude:
                continue
            for x0, y0, x1, y1 in boxes:
                if x0 <= x <= x1 and y0 <= y <= y1:
                    area = (x1 - x0) * (y1 - y0)
                    if best_area is None or area < best_area:
                        best_area = area
                        best_desig = desig
        return best_desig

    def add_placed_markers(self, svg: str, placed: frozenset[str]) -> str:
        """Overlay green border boxes on placed components."""
        if not placed:
            return svg
        frags = []
        for desig in placed:
            attr = html.escape(desig, quote=True)
            for x0, y0, x1, y1 in self._instance_bounds.get(desig, ()):
                frags.append(
                    f'<g data-placed-marker="{attr}">'
                    f'<rect x="{x0:.4f}" y="{y0:.4f}"'
                    f' width="{x1 - x0:.4f}" height="{y1 - y0:.4f}"'
                    f' fill="none" stroke="{PLACED_MARKER_COLOR}" stroke-width="0.250" /></g>'
                )
        return _insert_before_svg_close(svg, "".join(frags))

    def add_dnp_markers(self, svg: str, dnp: frozenset[str]) -> str:
        """Overlay red X markers on DNP (No Fit) components."""
        if not dnp:
            return svg
        frags = []
        for desig in dnp:
            attr = html.escape(desig, quote=True)
            for x0, y0, x1, y1 in self._instance_bounds.get(desig, ()):
                lines = "".join(
                    f'<line x1="{ax:.4f}" y1="{ay:.4f}" x2="{bx:.4f}" y2="{by:.4f}"'
                    f' stroke="{DNP_MARKER_COLOR}" stroke-width="0.250" stroke-linecap="round" />'
                    for ax, ay, bx, by in ((x0, y0, x1, y1), (x1, y0, x0, y1))
                )
                frags.append(f'<g data-dnp-marker="{attr}">{lines}</g>')
        return _insert_before_svg_close(svg, "".join(frags))

    @property
    def note_scale(self) -> float:
        """Size (mm) of a unit of the note markers: visible on the whole board, without
        covering the neighbours of a part when zoomed in."""
        return min(max(max(self._viewbox[2:]) / 100, 0.5), 1.5) / 50

    def add_note_markers(self, svg: str, flags: Mapping[str, str], mirrored: bool = False) -> str:
        """Overlay the marker of a flag ("" for a note without one) on the corner of parts
        that is at the top right as seen. Mirrored in web/app.js."""
        x, y, w, h = self._viewbox
        scale = self.note_scale
        r = 60 * scale
        frags = []
        for desig, flag in sorted(flags.items()):
            for x0, y0, x1, _y1 in self._instance_bounds.get(desig, ()):
                cx = x0 - r / 2 if mirrored else x1 + r / 2
                cx = min(max(cx, x + r), x + w - r)  # not cut off at the edge of the picture
                cy = min(max(y0 - r / 2, y + r), y + h - r)
                frags.append(f'<g data-note-marker="{html.escape(desig, quote=True)}">'
                             f"{marker_svg(flag, cx, cy, scale, mirrored)}</g>")
        return _insert_before_svg_close(svg, "".join(frags))

    # Labels are sized in fractions of a millimetre, but the board SVG is drawn in
    # millimetre user units. QSvgRenderer rounds a <text> font-size attribute to an
    # integer *pixel* size, so a sub-1mm size collapses to 0 — spamming
    # "QFont::setPixelSize: Pixel size <= 0" and failing glyph-outline generation.
    # We instead emit every label at a fixed legible font size and scale it into
    # place with a transform, so the pixel size is never rounded to zero.
    _LABEL_FONT_PX = 64.0

    def add_designator_labels(self, svg: str, designators: set[str] | frozenset[str],
                              mirrored: bool = False, paper_size: float = 0.0) -> str:
        """Overlay designator text labels centered on the given components.

        mirrored: pass True when the viewer flips the board horizontally
        (bottom-side view). Each label then carries a local mirror transform so
        the outer flip leaves the text readable at the mirrored position.

        paper_size: for printing, which can't be zoomed: the smallest text allowed. Labels
        that would be smaller go above their part, at this size. They are black.
        """
        if not designators:
            return svg
        base = self._LABEL_FONT_PX
        color = "#000000" if paper_size else "#ffe000"
        frags = []
        for desig in designators:
            label = html.escape(desig)
            attr = html.escape(desig, quote=True)
            for x0, y0, x1, y1 in self._instance_bounds.get(desig, ()):
                w, h = x1 - x0, y1 - y0
                # Fit within the part: scale to the short side, shrink for long refs,
                # floor so tiny parts still get a legible label.
                size = min(min(w, h) * 0.55, (w * 1.6) / max(len(desig), 1))
                cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
                if size < paper_size:
                    size = paper_size
                    cy = y0 - size * 0.45
                size = max(size, 0.25)
                s = size / base
                # Negative x-scale on the bottom side counters the viewer's board flip.
                sx = -s if mirrored else s
                frags.append(
                    f'<text x="0" y="{base * 0.35:.4f}" font-size="{base:.0f}"'
                    f' text-anchor="middle" fill="{color}" font-family="sans-serif"'
                    f' data-desig-label="{attr}"'
                    f' transform="translate({cx:.4f} {cy:.4f}) scale({sx:.6f} {s:.6f})"'
                    f'>{label}</text>'
                )
        return _insert_before_svg_close(svg, "".join(frags))

    def marker_layer_svg(
        self,
        placed: frozenset[str],
        dnp: frozenset[str],
        labels: frozenset[str],
        mirrored: bool = False,
        notes: Mapping[str, str] = {},
    ) -> str:
        """Placed boxes, DNP crosses, designator labels and note markers (designator → flag),
        or "" if there are none."""
        if self._root is None or not (placed or dnp or labels or notes):
            return ""
        svg = ET.tostring(self._empty_layer(), encoding="unicode", short_empty_elements=False)
        svg = self.add_placed_markers(svg, placed)
        svg = self.add_dnp_markers(svg, dnp)
        svg = self.add_designator_labels(svg, labels, mirrored)
        return self.add_note_markers(svg, notes, mirrored)

    def board_layer_svg(self, hide: frozenset[str], show_silkscreen: bool, dimmed: bool) -> str:
        """The whole board without the hide designators, and with every other
        component dimmed if asked (i.e. as the backdrop to a selection)."""
        if self._root is None:
            return self._base_svg
        index = self._get_layer_index()
        return self._layer_svg(range(len(index.nodes)), frozenset(), hide, show_silkscreen, dimmed)

    def selection_layer(
        self, designators: frozenset[str], hide: frozenset[str], show_silkscreen: bool,
        color: str = SELECT_HIGHLIGHT_COLOR,
    ) -> tuple[str, list[tuple[float, float, float, float]]]:
        """Return (svg, boxes) to draw over a dimmed board layer to highlight designators.

        boxes (SVG coordinates) cover everything the designators draw. The svg holds
        those parts recoloured *plus* every other element reaching into a box, in
        document order, so clearing the boxes and drawing it there reproduces the
        board exactly, including parts and outlines that overlap the selection.
        """
        if self._root is None or not designators:
            return "", []
        index = self._get_layer_index()
        boxes: list[tuple[float, float, float, float]] = []
        for desig in designators - hide:
            boxes.extend(index.component_boxes(desig, show_silkscreen))
        if not boxes:
            return "", []
        nodes = index.nodes_touching(boxes)
        return self._layer_svg(nodes, designators, hide, show_silkscreen, True, color), boxes

    def paper_board_svg(self, side: str) -> str:
        """The board seen from a side in light grey, to print. It has the outline and the
        parts with their silkscreen, but no copper pours or silkscreen artwork."""
        if self._root is None:
            return ""
        hide = self.hidden_designators_for_side(side)

        def style(elem: ET.Element) -> dict[str, str] | None:
            attrib = _paper_attrib(elem)
            desig = elem.get("data-component")
            if attrib is None or desig in hide:
                return None
            if desig is None:
                drawn = len(elem) or elem.get("data-layer-role") in (None, "mechanical")
                return _recolored(attrib, _PAPER_LINE_COLOR) if drawn else None
            _recolored(attrib, _PAPER_PART_COLOR)
            if attrib.get("fill", "").startswith("url("):  # the stripes of pin 1
                attrib["fill"] = _PAPER_PIN1_COLOR
            return attrib

        return self._styled_svg(range(len(self._get_layer_index().nodes)), style)

    def paper_selection_svg(self, side: str, designators: Iterable[str], placed: frozenset[str],
                            dnp: frozenset[str], label_size: float) -> str:
        """Parts to print over paper_board_svg: highlighted, marked and labelled as on the
        screen, with labels no smaller than label_size (mm on the board)."""
        if self._root is None:
            return ""
        shown = frozenset(designators)

        def style(elem: ET.Element) -> dict[str, str] | None:
            attrib = _paper_attrib(elem)
            if attrib is None or _is_silkscreen(elem):  # stays grey: it may lie on other parts
                return None
            return _recolored(attrib, SELECT_HIGHLIGHT_COLOR)

        svg = self._styled_svg(self._get_layer_index().component_nodes(shown), style)
        svg = self.add_placed_markers(svg, shown & placed)
        svg = self.add_dnp_markers(svg, (shown & dnp) - placed)
        return self.add_designator_labels(svg, shown, side == "BOTTOM", label_size)

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _get_layer_index(self) -> "_LayerIndex":
        if self._layer_index is None:
            self._layer_index = _LayerIndex(self._root)
        return self._layer_index

    def _empty_layer(self) -> ET.Element:
        """A childless copy of the root, so every layer has the same size and viewBox."""
        return ET.Element(self._root.tag, _drawing_attrib(self._root))

    def _layer_svg(self, nodes, selected: frozenset[str], hide: frozenset[str],
                   show_silkscreen: bool, dimmed: bool,
                   color: str = SELECT_HIGHLIGHT_COLOR) -> str:
        """Serialise the given index nodes (ascending, parents included), styled for display."""
        def style(elem: ET.Element) -> dict[str, str] | None:
            silkscreen = _is_silkscreen(elem)
            desig = elem.get("data-component")
            if (silkscreen and not show_silkscreen) or desig in hide:
                return None
            attrib = _drawing_attrib(elem)
            if silkscreen:
                attrib["display"] = "inline"
                attrib["opacity"] = "0.75"
            if desig in selected:
                _recolored(attrib, color)
            elif dimmed and desig is not None:
                attrib["opacity"] = "0.20"
            return attrib

        return self._styled_svg(nodes, style)

    def _styled_svg(self, nodes: Iterable[int],
                    style: Callable[[ET.Element], dict[str, str] | None]) -> str:
        """Serialise the given index nodes (ascending, parents included). style gives the
        attributes to draw an element with, or None to leave it and its contents out."""
        index = self._get_layer_index()
        root = self._empty_layer()
        root.extend(index.defs)
        built = {-1: root}
        for i in nodes:
            elem, parent = index.nodes[i]
            attrib = style(elem) if parent in built else None
            if attrib is not None:
                built[i] = ET.SubElement(built[parent], elem.tag, attrib)
        return ET.tostring(root, encoding="unicode")

    def _build_bom(self) -> None:
        self._parts = []
        self._other_sides = {}
        for comp in self._pcbdoc.components:
            kind = getattr(comp, "component_kind", None)
            if kind is not None:
                kind_val = kind.value if hasattr(kind, "value") else int(kind)
                if kind_val in _BOM_EXCLUDE_KIND_VALUES:
                    layer = str(getattr(comp, "layer", None) or "").upper()
                    side = next((side for side in ("TOP", "BOTTOM") if side in layer), None)
                    if side is not None:
                        self._other_sides[comp.designator] = side
                    continue

            params = comp.parameters or {}
            extra = {str(v).strip() for v in params.values() if v}
            for attr in ("part_number", "mpn", "item_id", "design_item_id", "library_ref", "component_name", "comment"):
                extra.add(str(getattr(comp, attr, None) or "").strip())
            part_number = _extract_part_number(params, comp)
            comment = str(params.get("Comment") or params.get("Value") or "").strip()
            value = str(params.get("Value") or "").strip()
            self._parts.append(_Part(
                comp=comp,
                designator=comp.designator,
                layer=str(getattr(comp, "layer", "TOP") or "TOP").upper(),
                params=params,
                part_number=part_number,
                # A blank Comment does not hide the value of a part that has nothing else
                comment=comment if comment or part_number else value,
                value=value,
                footprint=str(getattr(comp, "footprint", "") or "").strip(),
                description=str(getattr(comp, "description", "") or "").strip(),
                extra=frozenset(extra - {""}),
            ))
        self._bom = _group_parts(self._parts)

    def _render_base_svg(self, report=None) -> None:
        def _report(pct: int, msg: str) -> None:
            if report:
                report(pct, msg)

        from altium_monkey import PcbSvgRenderOptions

        options = PcbSvgRenderOptions(
            show_board_outline=True,
            include_view_box=True,
            drill_hole_mode="none",  # skip drill holes; vias are stripped anyway
            visible_layers=_layers_to_render(self._pcbdoc),
        )

        _report(18, "Rendering SVG…")
        raw = self._pcbdoc.to_svg(options=options)

        _report(90, "Post-processing SVG…")
        try:
            root = ET.fromstring(raw)
        except ET.ParseError:
            self._base_svg = raw
            return
        _strip_non_assembly_elements(root)
        _add_pin1_markers(root)

        _report(95, "Applying layout corrections…")
        self._apply_channel_routing_corrections(root)
        _refit_viewbox_to_board_outline(root)

        try:
            vb = (root.get("viewBox") or "0 0 0 0").split()
            self._viewbox = (float(vb[0]), float(vb[1]), float(vb[2]), float(vb[3]))
        except (ValueError, IndexError):
            self._viewbox = (0.0, 0.0, 0.0, 0.0)

        self._component_svg_bounds, self._instance_bounds = _compute_bounds(
            _index_component_elements(root)
        )
        self._root = root
        self._base_svg = ET.tostring(root, encoding="unicode", xml_declaration=False)

    def _load_channel_routing_anchors(self) -> dict[str, tuple[float, float]]:
        """Read <board stem>.anchors.json, or fall back to the legacy built-in anchors.

        A malformed file is ignored with a warning rather than failing the load.
        """
        if self.filepath is None:
            return {}
        path = self.filepath.with_suffix(".anchors.json")
        if not path.exists():
            return _CHANNEL_ROUTING_ANCHORS.get(self.filepath.name, {})
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict):
                raise ValueError('expected {"designator": [x_mm, y_mm]}')
            for desig, pos in data.items():
                if not (
                    isinstance(pos, list)
                    and len(pos) == 2
                    and all(type(v) in (int, float) and math.isfinite(v) for v in pos)
                ):
                    raise ValueError(f"{desig} must be [x_mm, y_mm]")
            return {desig: (float(x), float(y)) for desig, (x, y) in data.items()}
        except (OSError, ValueError, OverflowError) as exc:
            self.warnings.append(f"ignored {path.name}: {exc}")
            return {}

    def _apply_channel_routing_corrections(self, root: ET.Element) -> None:
        """
        Fix components whose SVG positions are in the sub-sheet template coordinate
        system instead of the board coordinate system (missing room definition).
        """
        anchors = self._load_channel_routing_anchors()
        if not anchors:
            return

        doc = self._pcbdoc
        bbox = doc.board.outline.bounding_box
        board_x_min, board_y_min, board_x_max, board_y_max = bbox

        comp_by_desig = {c.designator: c for c in doc.components}

        # Group outside-board components by hierarchical path
        outside_by_path: dict[str, list] = defaultdict(list)
        for comp in doc.components:
            x = comp.get_x_mils()
            y = comp.get_y_mils()
            if x < board_x_min or x > board_x_max or y < board_y_min or y > board_y_max:
                hp = (getattr(comp, "source_hierarchical_path", "") or "").strip()
                outside_by_path[hp].append(comp)

        # For each anchor, compute the correction and find affected components
        delta_to_designators: dict[tuple[float, float], set[str]] = defaultdict(set)

        for desig, (correct_x_mm, correct_y_mm) in anchors.items():
            anchor = comp_by_desig.get(desig)
            if anchor is None:
                self.warnings.append(f"anchor {desig} is not on this board")
                continue
            correct_abs_x = doc.board.origin_x + correct_x_mm / _MIL_TO_MM
            correct_abs_y = doc.board.origin_y + correct_y_mm / _MIL_TO_MM
            delta_x_mils = correct_abs_x - anchor.get_x_mils()
            delta_y_mils = correct_abs_y - anchor.get_y_mils()
            delta_x_mm = delta_x_mils * _MIL_TO_MM
            delta_y_mm = -delta_y_mils * _MIL_TO_MM  # SVG Y axis is inverted

            anchor_hp = (getattr(anchor, "source_hierarchical_path", "") or "").strip()
            for comp in outside_by_path.get(anchor_hp, []):
                delta_to_designators[(delta_x_mm, delta_y_mm)].add(comp.designator)

        for (dx, dy), affected in delta_to_designators.items():
            _translate_displaced_components(root, affected, dx, dy)


# ------------------------------------------------------------------
# Module-level helpers
# ------------------------------------------------------------------

def _natural_key(designator: str) -> tuple[str, int, str]:
    m = re.match(r"([A-Za-z]+)(\d+)(.*)", designator.strip())
    if m is None:
        return (designator.upper(), -1, "")
    prefix, num, suffix = m.groups()
    return (prefix.upper(), int(num), suffix.upper())


def _group_parts(parts: list[_Part]) -> list[BomEntry]:
    """BOM rows of identical parts, in the natural order of their first designators."""
    groups: dict[tuple[str, ...], list[_Part]] = {}
    for part in parts:
        groups.setdefault(part.key, []).append(part)
    layers = {part.designator: part.layer for part in parts}

    bom: list[BomEntry] = []
    for key, members in groups.items():
        first = members[0]
        designators = sorted((p.designator for p in members), key=_natural_key)
        bom.append(BomEntry(
            comment=first.name,
            quantity=len(designators),
            designators=designators,
            description=first.description,
            part_number=first.part_number,
            extra_text=" ".join(sorted(frozenset().union(*(p.extra for p in members)))),
            designator_layers={d: layers[d] for d in designators},
            top_refs=[d for d in designators if "BOTTOM" not in layers[d]],
            bot_refs=[d for d in designators if "BOTTOM" in layers[d]],
            footprint=first.footprint,
            key=key,
            substitutes={p.designator: p.substitute for p in members if p.substitute},
        ))
    bom.sort(key=lambda e: _natural_key(e.designators[0]))
    return bom


def _substitute(part: _Part, override: PartOverride) -> _Part:
    """The part as a variant has it, or the same part if nothing about it changes."""
    # Parameter names are case-insensitive; keep the board's spelling of them
    names = {"comment": "Comment", "value": "Value"}
    names.update((k.lower(), k) for k in part.params)
    changed = {names.get(k.lower(), k): v for k, v in override.params.items()}
    params = {**part.params, **changed}
    for name in ("Comment", "Value"):
        if changed.get(name, "").startswith("="):  # refers to another parameter
            target = names.get(changed[name][1:].strip().lower(), "")
            changed[name] = params[name] = str(params.get(target) or "").strip()

    # The board has the description, and often the comment, outside its parameters
    base = {**part.params, "Comment": part.comment}
    base.setdefault(names.get("description", "Description"), part.description)
    changes = []
    for name, new in changed.items():
        old = str(base.get(name) or "").strip()
        if old != new:
            changes.append(f"{name}: {old or '(blank)'} → {new or '(blank)'}")
    footprint = override.footprint or next(
        (v for k, v in changed.items() if k.lower() in ("footprint", "pcb footprint") and v
         and v != str(part.params.get(k) or "").strip()), "")
    if not footprint or footprint.lower() == part.footprint.lower():
        footprint = part.footprint
    if not (override.alternate or changes or footprint != part.footprint):
        return part

    if override.alternate:
        # Never show what the file leaves out as if it were known to be the same: the
        # base part's number or name would have the wrong part fitted.
        comment = changed.get("Comment") or changed.get("Value") or ""
        part_number = _extract_part_number(changed, None) or override.part
        description = ""
        extra = {*changed.values(), override.part}
    else:
        comment = str(params.get("Comment") or params.get("Value") or "").strip()
        if "Value" in changed and "Comment" not in changed and part.comment == part.value:
            comment = changed["Value"]  # the comment is the value on most passives
        part_number = _extract_part_number(params, part.comp)
        description = part.description
        gone = {str(part.params.get(name) or "").strip() for name in changed}
        extra = {*(part.extra - gone), *changed.values()}
    return replace(
        part,
        params=params,
        part_number=part_number,
        comment=comment,
        value=str(params.get("Value") or "").strip(),
        footprint=footprint,
        description=next(
            (v for k, v in changed.items() if k.lower() == "description"), description),
        extra=frozenset(extra - {""}),
        substitute=Substitute(
            override.alternate,
            # Altium's default comment is "*"
            part.name if part.name != "*" else part.part_number or part.name,
            part.part_number, part.description,
            part.footprint, footprint, tuple(changes),
        ),
    )


def _insert_before_svg_close(svg: str, fragment: str) -> str:
    """Insert an XML fragment immediately before the closing </svg> tag."""
    if not fragment:
        return svg
    i = svg.rfind("</svg>")
    if i < 0:
        return svg
    return f"{svg[:i]}{fragment}{svg[i:]}"


def _is_silkscreen(elem: ET.Element) -> bool:
    return "silkscreen-element" in (elem.get("class") or "")


def _drawing_attrib(elem: ET.Element) -> dict[str, str]:
    """Attributes that affect drawing; the renderer's metadata is most of the file."""
    return {
        k: v for k, v in elem.attrib.items()
        if not k.startswith("data-") and k not in ("id", "class")
    }


def _recolored(attrib: dict[str, str], color: str) -> dict[str, str]:
    """Change the real colours among an element's attributes, preserving 'none' and
    url(...) refs. Returns the same dict."""
    for name in ("fill", "stroke"):
        val = attrib.get(name)
        if val and val != "none" and not val.startswith("url("):
            attrib[name] = color
    return attrib


def _paper_attrib(elem: ET.Element) -> dict[str, str] | None:
    """Attributes to print an element with, or None for paste and solder mask openings,
    which only repeat the pads."""
    if elem.get("data-layer-role") in ("paste", "soldermask"):
        return None
    attrib = _drawing_attrib(elem)
    attrib.pop("display", None)  # silkscreen is hidden until it is asked for
    return attrib


class _LayerIndex:
    """The board SVG flattened to document order, with a spatial index over it."""

    _GRID = 48  # cells along each axis of the viewBox

    def __init__(self, root: ET.Element) -> None:
        self.defs: list[ET.Element] = []
        self.nodes: list[tuple[ET.Element, int]] = []  # (element, parent node or -1)
        # Always drawn: groups, and anything whose extent is unknown
        self._unbounded: list[int] = []
        # Extent of each other node, including its stroke
        self._boxes: dict[int, tuple[float, float, float, float]] = {}
        self._by_designator: dict[str, list[int]] = {}
        self._add_children(root, -1)

        try:
            x, y, w, h = (float(v) for v in (root.get("viewBox") or "").split())
        except ValueError:
            x, y, w, h = 0.0, 0.0, 0.0, 0.0
        self._origin = (x, y)
        self._cell = max(w, h) / self._GRID or 1.0
        # The viewer rounds boxes out to whole pixels, exposing a little more than was
        # asked for. This covers that until the board is under about 300 pixels across.
        self._margin = max(w, h) / 100
        self._cells: dict[tuple[int, int], list[int]] = defaultdict(list)
        for i, box in self._boxes.items():
            for cell in self._cells_of(box):
                self._cells[cell].append(i)

    def _add_children(self, parent: ET.Element, parent_index: int) -> None:
        for elem in parent:
            tag = elem.tag.rsplit("}", 1)[-1]
            if tag == "defs":
                self.defs.append(elem)
                continue
            if tag == "metadata":
                continue
            i = len(self.nodes)
            self.nodes.append((elem, parent_index))
            desig = elem.get("data-component")
            if desig is not None:
                self._by_designator.setdefault(desig, []).append(i)
            box = None if len(elem) else _element_bounds(elem)
            if box is None:
                self._unbounded.append(i)
                self._add_children(elem, i)
                continue
            pad = 0.0
            if elem.get("stroke", "none") != "none":
                try:
                    # Half the width, or up to twice it at a mitred corner
                    pad = 2 * float(elem.get("stroke-width", 1))
                except ValueError:
                    pad = 2.0
            self._boxes[i] = (box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad)

    def _cells_of(self, box: tuple[float, float, float, float]):
        """Grid cells a box covers; anything off the board falls in the edge cells."""
        def cell(v: float, origin: float) -> int:
            return min(max(int((v - origin) / self._cell), 0), self._GRID)

        x, y = self._origin
        for col in range(cell(box[0], x), cell(box[2], x) + 1):
            for row in range(cell(box[1], y), cell(box[3], y) + 1):
                yield col, row

    def component_boxes(
        self, desig: str, show_silkscreen: bool,
    ) -> list[tuple[float, float, float, float]]:
        """Drawn extent of each instance of a designator (see _compute_bounds)."""
        per_uid: dict[str, list[tuple[float, float, float, float]]] = {}
        for i in self._by_designator.get(desig, ()):
            elem = self.nodes[i][0]
            if i in self._boxes and (show_silkscreen or not _is_silkscreen(elem)):
                per_uid.setdefault(elem.get("data-component-uid") or "", []).append(self._boxes[i])
        return [_union(boxes) for boxes in per_uid.values()]

    def component_nodes(self, designators: Iterable[str]) -> list[int]:
        """Nodes of some components, with every group, in document order."""
        return sorted({*self._unbounded,
                       *(i for d in designators for i in self._by_designator.get(d, ()))})

    def nodes_touching(self, boxes: list[tuple[float, float, float, float]]) -> list[int]:
        """Nodes that may draw in or right beside any of the boxes, with their groups,
        in document order."""
        found = set(self._unbounded)
        m = self._margin
        for box in boxes:
            x0, y0, x1, y1 = box[0] - m, box[1] - m, box[2] + m, box[3] + m
            for cell in self._cells_of((x0, y0, x1, y1)):
                for i in self._cells.get(cell, ()):
                    b = self._boxes[i]
                    if b[0] <= x1 and b[2] >= x0 and b[1] <= y1 and b[3] >= y0:
                        found.add(i)
        return sorted(found)


def _layers_to_render(doc) -> set | None:
    """The layers altium_monkey would render by default, minus mechanical layers holding
    nothing but what _strip_non_assembly_elements deletes (component graphics and text).

    The renderer goes through every primitive on the board once per layer, so each layer
    left out saves real time. Returns None (render the default layers) when the default
    copper layers can't be worked out simply.
    """
    from altium_monkey import PcbLayer
    from altium_monkey.altium_resolved_layer_stack import resolved_layer_stack_from_pcbdoc

    # A through via puts every copper layer of the stack in the default set. Without one
    # it depends on what is on each layer, and pads must not turn up on extra layers.
    if not any(
        via.layer_start <= PcbLayer.TOP and via.layer_end >= PcbLayer.BOTTOM
        and not via.is_keepout
        for via in doc.vias
    ):
        return None
    try:
        stack = resolved_layer_stack_from_pcbdoc(doc)
    except Exception:  # the renderer treats a stack it can't read as unknown too
        return None
    layers = {
        PcbLayer(layer.legacy_id) for layer in stack.layers
        if layer.legacy_id is not None and PcbLayer.TOP <= layer.legacy_id <= PcbLayer.BOTTOM
    }
    if len(layers) < 2:
        return None

    # Pads open these without being on them; a layer that ends up empty is not output
    layers |= {PcbLayer.TOP_SOLDER, PcbLayer.BOTTOM_SOLDER,
               PcbLayer.TOP_PASTE, PcbLayer.BOTTOM_PASTE}
    component_count = len(doc.components)
    for primitives in (doc.tracks, doc.arcs, doc.pads, doc.fills, doc.regions,
                       doc.shapebased_regions, doc.texts):
        for primitive in primitives:
            layer = PcbLayer.from_byte(int(primitive.layer))
            if layer is None or layer in layers or layer.is_copper():
                continue
            if layer.is_mechanical():
                index = primitive.component_index
                if primitives is doc.texts or (
                    index is not None and 0 <= index < component_count
                    and (doc.components[index].designator or "").strip()
                ):
                    continue
            layers.add(layer)
    return layers


def _strip_non_assembly_elements(root: ET.Element) -> None:
    """
    Single-pass SVG cleanup (in place):
    - Via drill holes (data-hole-owner="via")
    - Copper tracks, fills, and via rings (data-net-index present, no data-component)
    - Mechanical footprint elements such as courtyard (data-layer-role="mechanical" with data-component)
    - Silkscreen elements are tagged with class="silkscreen-element" (hidden by default)
    """
    for parent in list(root.iter()):
        to_remove = []
        for child in parent:
            net_index = child.get("data-net-index")
            component = child.get("data-component")
            if child.get("data-layer-role") == "silkscreen":
                cls = child.get("class", "")
                if "silkscreen-element" not in cls:
                    child.set("class", f"silkscreen-element {cls}".strip())
                    child.set("display", "none")
            elif (
                child.get("data-hole-owner") == "via"
                or (net_index is not None and component is None)
                or (child.get("data-layer-role") == "mechanical" and component is not None)
                or child.get("data-primitive") == "text"
            ):
                to_remove.append(child)
        for child in to_remove:
            parent.remove(child)


def _translate_displaced_components(
    root: ET.Element,
    affected: set[str],
    delta_x_mm: float,
    delta_y_mm: float,
) -> None:
    """Apply translate(dx dy) to elements with data-component in the affected set (in place)."""
    translate = f"translate({delta_x_mm:.4f} {delta_y_mm:.4f})"

    for elem in root.iter():
        comp = elem.get("data-component")
        if comp is not None and comp in affected:
            existing = elem.get("transform", "")
            elem.set("transform", f"{translate} {existing}".strip())


def _add_pin1_markers(root: ET.Element) -> None:
    """Apply a diagonal stripe fill to pads with designator '1' to mark component pin 1 (in place)."""
    pin1_elems = [e for e in root.iter() if e.get("data-pad-designator") == "1"]
    if not pin1_elems:
        return

    defs_tag = f"{{{SVG_NS}}}defs"
    defs = root.find(defs_tag)
    if defs is None:
        defs = ET.Element(defs_tag)
        root.insert(0, defs)

    # linearGradient with objectBoundingBox is transform-independent, so it renders
    # correctly for both top-side and bottom-side pads (bottom pads live inside
    # mirrored groups that break patternUnits="userSpaceOnUse" in Qt's SVG renderer).
    grad = ET.SubElement(defs, f"{{{SVG_NS}}}linearGradient")
    grad.set("id", "pin1-stripe")
    grad.set("gradientUnits", "objectBoundingBox")
    grad.set("x1", "0")
    grad.set("y1", "0")
    grad.set("x2", "1")
    grad.set("y2", "1")

    for offset, color in [
        ("0",   "#ff8800"), ("0.2", "#ff8800"),
        ("0.2", "#ffffff"), ("0.4", "#ffffff"),
        ("0.4", "#ff8800"), ("0.6", "#ff8800"),
        ("0.6", "#ffffff"), ("0.8", "#ffffff"),
        ("0.8", "#ff8800"), ("1",   "#ff8800"),
    ]:
        stop = ET.SubElement(grad, f"{{{SVG_NS}}}stop")
        stop.set("offset", offset)
        stop.set("stop-color", color)

    for elem in pin1_elems:
        elem.set("fill", "url(#pin1-stripe)")


_PATH_SEGMENT_RE = re.compile(r"([MLHVCSQTAZmlhvcsqtaz])([^MLHVCSQTAZmlhvcsqtaz]*)")
_NUMBER_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_PATH_ARG_COUNT = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7}


def _arc_extremes(
    x0: float, y0: float, rx: float, ry: float, rotation: float,
    large: bool, sweep: bool, x1: float, y1: float,
) -> list[tuple[float, float]]:
    """Points where an SVG arc reaches its min/max x and y, excluding its endpoints.

    Endpoint-to-centre conversion per SVG 1.1 appendix F.6.5.
    """
    rx, ry = abs(rx), abs(ry)
    if rx == 0 or ry == 0 or (x0 == x1 and y0 == y1):
        return []
    phi = math.radians(rotation)
    cos_p, sin_p = math.cos(phi), math.sin(phi)
    hx, hy = (x0 - x1) / 2, (y0 - y1) / 2
    # Start point in the unit-circle frame centred on the chord midpoint
    ux = (cos_p * hx + sin_p * hy) / rx
    uy = (-sin_p * hx + cos_p * hy) / ry
    d2 = ux * ux + uy * uy
    if d2 > 1:  # radii too small to span the endpoints: scale them up
        scale = math.sqrt(d2)
        rx, ry, ux, uy, d2 = rx * scale, ry * scale, ux / scale, uy / scale, 1.0
    k = math.sqrt((1 - d2) / d2) * (-1 if large == sweep else 1)
    cu, cv = k * uy, -k * ux
    cx = cos_p * cu * rx - sin_p * cv * ry + (x0 + x1) / 2
    cy = sin_p * cu * rx + cos_p * cv * ry + (y0 + y1) / 2

    start = math.atan2(uy - cv, ux - cu)
    end = math.atan2(-uy - cv, -ux - cu)
    if not sweep:
        start, end = end, start
    extent = (end - start) % math.tau

    points = []
    for theta in (math.atan2(-ry * sin_p, rx * cos_p), math.atan2(ry * cos_p, rx * sin_p)):
        for t in (theta, theta + math.pi):
            if (t - start) % math.tau <= extent:
                ex, ey = rx * math.cos(t), ry * math.sin(t)
                points.append((cx + cos_p * ex - sin_p * ey, cy + sin_p * ex + cos_p * ey))
    return points


def _svg_path_bounds(d: str) -> tuple[float, float, float, float] | None:
    """Bounding box of an SVG path d attribute (all commands, absolute and relative).

    Exact for lines and arcs; Bezier curves are bounded by their control points,
    which can only over-estimate. Arc flags must be separated from their neighbours.
    """
    xs: list[float] = []
    ys: list[float] = []
    x = y = start_x = start_y = 0.0
    ctrl_x = ctrl_y = 0.0  # last control point, reflected by S and T
    prev = ""
    for letter, arg_text in _PATH_SEGMENT_RE.findall(d):
        cmd = letter.upper()
        if cmd == "Z":
            x, y = start_x, start_y
            prev = cmd
            continue
        nums = [float(n) for n in _NUMBER_RE.findall(arg_text)]
        count = _PATH_ARG_COUNT[cmd]
        for i in range(0, len(nums) - count + 1, count):
            args = nums[i:i + count]
            ox, oy = (x, y) if letter.islower() else (0.0, 0.0)
            if cmd == "H":
                nx, ny = ox + args[0], y
            elif cmd == "V":
                nx, ny = x, oy + args[0]
            else:
                nx, ny = ox + args[-2], oy + args[-1]
            if cmd == "A":
                for px, py in _arc_extremes(x, y, args[0], args[1], args[2],
                                            args[3] != 0, args[4] != 0, nx, ny):
                    xs.append(px)
                    ys.append(py)
            elif cmd in "CSQT":
                if cmd in "ST":
                    if prev in ("CS" if cmd == "S" else "QT"):
                        ctrl_x, ctrl_y = 2 * x - ctrl_x, 2 * y - ctrl_y
                    else:
                        ctrl_x, ctrl_y = x, y
                    xs.append(ctrl_x)
                    ys.append(ctrl_y)
                for j in range(0, count - 2, 2):
                    ctrl_x, ctrl_y = ox + args[j], oy + args[j + 1]
                    xs.append(ctrl_x)
                    ys.append(ctrl_y)
            elif cmd == "M" and i == 0:
                start_x, start_y = nx, ny
            x, y = nx, ny
            xs.append(x)
            ys.append(y)
            prev = cmd
    return (min(xs), min(ys), max(xs), max(ys)) if xs else None


def _refit_viewbox_to_board_outline(root: ET.Element) -> None:
    """
    Update the SVG viewBox, width, and height to be centred on the board outline (in place).

    This ensures the board centroid sits at exactly (W/2, H/2) in scene coordinates,
    so horizontal flip (used for bottom-side view) mirrors around the board centroid
    rather than an arbitrary SVG origin.
    """
    bounds = None
    for elem in root.iter():
        if elem.get("data-feature") == "board-outline":
            bounds = _svg_path_bounds(elem.get("d", ""))
            break
    if bounds is None:
        return
    x0, y0, x1, y1 = bounds
    if x1 <= x0 or y1 <= y0:
        return
    pad = 1.0
    vw = x1 - x0 + 2 * pad
    vh = y1 - y0 + 2 * pad
    root.set("viewBox", f"{x0 - pad:.4f} {y0 - pad:.4f} {vw:.4f} {vh:.4f}")
    root.set("width", f"{vw:.4f}")
    root.set("height", f"{vh:.4f}")


_TRANSFORM_RE = re.compile(r"(translate|rotate)\s*\(([^)]*)\)")


def _elem_matrix(elem: ET.Element) -> tuple[float, float, float, float, float, float] | None:
    """Return an element's transform as an SVG matrix (a, b, c, d, e, f), or None if it has none.

    altium_monkey only emits rotate(angle cx cy), on pads and fills, and never
    transforms the groups around them (we don't use its mirror_x option);
    _translate_displaced_components prepends translate(x y). Nothing else occurs.
    """
    text = elem.get("transform")
    if not text:
        return None
    a, b, c, d, e, f = 1.0, 0.0, 0.0, 1.0, 0.0, 0.0
    for name, arg_text in _TRANSFORM_RE.findall(text):
        args = [float(n) for n in _NUMBER_RE.findall(arg_text)]
        if not args:
            continue
        if name == "translate":
            tx, ty = args[0], args[1] if len(args) > 1 else 0.0
        else:
            cx, cy = args[1:3] if len(args) >= 3 else (0.0, 0.0)
            cos_t, sin_t = math.cos(math.radians(args[0])), math.sin(math.radians(args[0]))
            tx = cx - cos_t * cx + sin_t * cy
            ty = cy - sin_t * cx - cos_t * cy
        e, f = a * tx + c * ty + e, b * tx + d * ty + f
        if name == "rotate":
            a, b, c, d = (a * cos_t + c * sin_t, b * cos_t + d * sin_t,
                          c * cos_t - a * sin_t, d * cos_t - b * sin_t)
    return a, b, c, d, e, f


def _index_component_elements(root: ET.Element) -> dict[str, list[ET.Element]]:
    """Map designator → all elements carrying that data-component attribute."""
    index: dict[str, list[ET.Element]] = {}
    for elem in root.iter():
        comp = elem.get("data-component")
        if comp is not None:
            index.setdefault(comp, []).append(elem)
    return index


def _element_bounds(elem: ET.Element) -> tuple[float, float, float, float] | None:
    """Axis-aligned bbox of a single shape element (ignoring its stroke), or None."""
    tag = elem.tag.rsplit("}", 1)[-1]
    try:
        if tag == "rect":
            x0 = float(elem.get("x", 0))
            y0 = float(elem.get("y", 0))
            x1 = x0 + float(elem.get("width", 0))
            y1 = y0 + float(elem.get("height", 0))
        elif tag in ("circle", "ellipse"):
            cx = float(elem.get("cx", 0))
            cy = float(elem.get("cy", 0))
            rx = float(elem.get("r" if tag == "circle" else "rx", 0))
            ry = float(elem.get("r" if tag == "circle" else "ry", 0))
            x0, y0, x1, y1 = cx - rx, cy - ry, cx + rx, cy + ry
        elif tag == "path":
            bounds = _svg_path_bounds(elem.get("d", ""))
            if bounds is None:
                return None
            x0, y0, x1, y1 = bounds
        elif tag in ("polygon", "polyline", "line"):
            if tag == "line":
                nums = [float(elem.get(k, 0)) for k in ("x1", "y1", "x2", "y2")]
            else:
                nums = [float(n) for n in _NUMBER_RE.findall(elem.get("points", ""))]
            points = list(zip(nums[::2], nums[1::2]))
            if not points:
                return None
            a, b, c, d, e, f = _elem_matrix(elem) or (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
            xs = [a * x + c * y + e for x, y in points]
            ys = [b * x + d * y + f for x, y in points]
            return (min(xs), min(ys), max(xs), max(ys))
        else:
            return None
    except (ValueError, TypeError):
        return None

    matrix = _elem_matrix(elem)
    if matrix is None:
        return (x0, y0, x1, y1)
    a, b, c, d, e, f = matrix
    mx, my = (x0 + x1) / 2, (y0 + y1) / 2
    hw, hh = (x1 - x0) / 2, (y1 - y0) / 2
    cx, cy = a * mx + c * my + e, b * mx + d * my + f
    if tag in ("circle", "ellipse"):
        # A rotated ellipse is tighter than its rotated bounding box
        half_w, half_h = math.hypot(a * hw, c * hh), math.hypot(b * hw, d * hh)
    else:
        half_w, half_h = abs(a) * hw + abs(c) * hh, abs(b) * hw + abs(d) * hh
    return (cx - half_w, cy - half_h, cx + half_w, cy + half_h)


def _union(
    boxes: list[tuple[float, float, float, float]],
) -> tuple[float, float, float, float]:
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def _compute_bounds(
    comp_elems: dict[str, list[ET.Element]],
) -> tuple[
    dict[str, tuple[float, float, float, float]],
    dict[str, list[tuple[float, float, float, float]]],
]:
    """Compute per-designator and per-instance bounding boxes in one pass.

    Instances are separated by data-component-uid, which distinguishes components
    that share the same designator (channel routing can rename a component to a
    colliding name). The per-designator box is the union of its instance boxes.

    <line> elements are silkscreen tracks, which often run well outside the part (and
    are usually hidden), so they only count for an instance that has nothing else.
    """
    desig_bounds: dict[str, tuple[float, float, float, float]] = {}
    instance_bounds: dict[str, list[tuple[float, float, float, float]]] = {}

    for desig, elems in comp_elems.items():
        per_uid: dict[str, list[tuple[float, float, float, float]]] = {}
        lines: dict[str, list[tuple[float, float, float, float]]] = {}
        for elem in elems:
            b = _element_bounds(elem)
            if b is None:
                continue
            uid = elem.get("data-component-uid") or desig
            is_line = elem.tag.rsplit("}", 1)[-1] == "line"
            (lines if is_line else per_uid).setdefault(uid, []).append(b)

        for uid, bs in lines.items():
            per_uid.setdefault(uid, bs)

        boxes = [_union(bs) for bs in per_uid.values()]
        if boxes:
            desig_bounds[desig] = _union(boxes)
            instance_bounds[desig] = boxes

    return desig_bounds, instance_bounds


def sibling_project(board: Path) -> Path | None:
    """The .PrjPcb to load with a board: the one in its folder, if there is just one."""
    try:
        projects = [p for p in board.parent.iterdir() if p.suffix.lower() == ".prjpcb"]
    except OSError:
        return None
    return projects[0] if len(projects) == 1 else None


def _read_project_text(path: Path | str) -> str:
    """A .PrjPcb is in the ANSI code page unless a byte order mark says otherwise;
    other tools write plain UTF-8."""
    raw = Path(path).read_bytes()
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16", errors="replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def parse_prjpcb_variants(path: Path | str) -> tuple[str, dict[str, Variant]]:
    """Parse a .PrjPcb file and return (default_variant_name, variants by name).

    Always includes an empty '[No Variations]'. A second variant of the same name gets
    "_1" added, as Altium does on saving, and one without a name is called "Variant N".

    Each [ProjectVariantN] section has a row per affected part, by physical designator:
      Variation1=Designator=R1|UniqueId=\\ABCDEFGH|Kind=2|AlternatePart=NAME|AltLibLink_...
    Kind is 1 for not fitted, 2 for an alternate part, 0 for changed parameters only.
    Parameters that differ follow the row as pairs of lines:
      ParamVariation1=ParameterName=Value|VariantValue=4k7
      ParamDesignator1=R1
    Blank values are written as a space.
    """
    current_variant: str | None = None
    variants: dict[str, Variant] = {"[No Variations]": Variant()}
    section: dict[str, str] | None = None  # plain lines of the [ProjectVariantN] being read
    number = ""
    count = 0
    rows: list[dict[str, str]] = []  # its Variation lines, by lower-case field name
    params: list[dict[str, str]] = []  # parameters of each row
    pending: tuple[str, str, str] | None = None  # (number, name, value) of a ParamVariation

    def _flush() -> None:
        base = (section.get("Description") or section.get("Name")
                or f"Variant {number or count}")
        name, n = base, 0
        while name in variants:
            n += 1
            name = f"{base}_{n}"
        dnp, dnp_ids, overrides = set(), [], []
        for row, values in zip(rows, params):
            kind = row.get("kind")
            if kind == "1":
                dnp.add(row["designator"])  # its parameters are all blanked
                dnp_ids.append((row["designator"], row.get("uniqueid", "")))
            elif kind == "2" or values:
                alternate = kind == "2"
                same = row.get("altliblink_issamefootprint", "").lower() in ("true", "t", "1")
                overrides.append(PartOverride(
                    designator=row["designator"],
                    unique_id=row.get("uniqueid", ""),
                    alternate=alternate,
                    part=(row.get("alternatepart") or row.get("altliblink_designitemid", ""))
                    if alternate else "",
                    footprint=row.get("altliblink_footprint", "")
                    if alternate and not same else "",
                    params=values,
                ))
        variants[name] = Variant(frozenset(dnp), tuple(overrides), tuple(dnp_ids))

    for line in _read_project_text(path).splitlines():
        line = line.strip()
        if line.startswith("["):
            if section is not None:
                _flush()
            section = None
            if line.startswith("[ProjectVariant"):
                section, rows, params, pending = {}, [], [], None
                number = line[len("[ProjectVariant"):].rstrip("]")
                count += 1
            continue
        key, separator, value = line.partition("=")
        if not separator:
            continue
        value = value.strip()
        if key == "CurrentVariant" and current_variant is None:
            current_variant = value
        if section is None:
            continue
        if key.startswith("Variation"):
            row = _pipe_fields(value)
            if "designator" in row:
                rows.append(row)
                params.append({})
        elif key.startswith("ParamVariation"):
            row = _pipe_fields(value)
            if row.get("parametername"):
                pending = (key[len("ParamVariation"):], row["parametername"],
                           row.get("variantvalue", ""))
        elif key.startswith("ParamDesignator"):
            if pending is None or pending[0] != key[len("ParamDesignator"):]:
                continue
            # They follow their Variation line, but don't depend on it
            i = next((i for i in reversed(range(len(rows))) if rows[i]["designator"] == value), -1)
            if i < 0:
                rows.append({"designator": value})
                params.append({})
            params[i][pending[1]] = pending[2]
            pending = None
        else:
            section[key] = value
    if section is not None:
        _flush()

    default_name = current_variant if current_variant in variants else "[No Variations]"
    return default_name, variants


def _pipe_fields(text: str) -> dict[str, str]:
    """Fields of an Altium "Key=value|Key=value" line, by lower-case key."""
    pairs = (part.partition("=") for part in text.split("|") if "=" in part)
    return {key.strip().lower(): value.strip() for key, _, value in pairs}


def _extract_serial_number(params: dict, comp: object) -> str:
    """Extract serial number from Altium component parameters."""
    sn_keys = (
        "Serial Number", "Serial_Number", "SerialNumber", "Serial No", "Serial_No", "Serial#",
        "S/N", "SN", "Serial"
    )
    for key in sn_keys:
        val = params.get(key)
        if val and str(val).strip():
            return str(val).strip()

    lower_sn = {k.lower() for k in sn_keys}
    for k, v in params.items():
        if k.lower() in lower_sn:
            if v and str(v).strip():
                return str(v).strip()

    for attr in ("serial_number", "sn", "serial"):
        val = getattr(comp, attr, None)
        if val and str(val).strip():
            return str(val).strip()

    return ""


def _extract_part_number(params: dict, comp: object) -> str:
    """Extract serial number / MPN / part number from Altium component properties."""
    # Priority 1: Explicit Serial Number
    sn = _extract_serial_number(params, comp)
    if sn:
        return sn

    # Priority 2: MPN / Manufacturer Part Number
    mpn_keys = (
        "MPN", "Manufacturer Part Number", "Manufacturer_Part_Number",
        "Manufacturer Part #", "Mfg Part Number", "MP"
    )
    for key in mpn_keys:
        val = params.get(key)
        if val and str(val).strip():
            return str(val).strip()

    lower_mpn = {k.lower() for k in mpn_keys}
    for k, v in params.items():
        if k.lower() in lower_mpn:
            if v and str(v).strip():
                return str(v).strip()

    # Priority 3: Supplier Part Number / P/N / Part Number / SKU
    pn_keys = (
        "Supplier Part Number 1", "Supplier Part Number", "Order Code", "SKU",
        "P/N", "PN", "Part Number", "Part_Number", "PartNumber", "Part #", "Part#", "Part No", "Part_No"
    )
    for key in pn_keys:
        val = params.get(key)
        if val and str(val).strip():
            return str(val).strip()

    lower_pn = {k.lower() for k in pn_keys}
    for k, v in params.items():
        if k.lower() in lower_pn:
            if v and str(v).strip():
                return str(v).strip()

    # Priority 4: Design Item ID / Library Ref / Attributes
    for key in ("Design Item ID", "Component Name", "Library Ref", "LibRef", "Device"):
        val = params.get(key)
        if val and str(val).strip():
            return str(val).strip()

    for attr in ("mpn", "serial_number", "sn", "part_number", "item_id", "design_item_id", "library_ref", "component_name"):
        val = getattr(comp, attr, None)
        if val and str(val).strip():
            return str(val).strip()

    return ""
