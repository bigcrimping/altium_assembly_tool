"""exports.py — The files made from a BOM and its progress, shared by both UIs. No Qt imports.

The assembly sheets are printed from the browser as the HTML made here. The desktop app
writes them as a PDF (sheets_pdf.py), with the same headings, pictures and page layout.
"""
from __future__ import annotations

import csv
import html
import io
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from notes import Note, count_text, part_notes_of, severity, style
from pcb_model import DNP_MARKER_COLOR, PLACED_MARKER_COLOR, BomEntry, PcbModel
from population_state import PopulationState, UnitProgress

NO_VARIANT = "[No Variations]"


@dataclass(frozen=True)
class Export:
    """What to export: a board as fitted under a variant, and the progress on its units."""
    model: PcbModel
    variant: str
    bom: Sequence[BomEntry]  # every row, in the order shown; row numbers are places in it
    placed: frozenset[str]  # on the active unit
    dnp: frozenset[str]
    units: Sequence[UnitProgress]
    active_unit: str
    part_notes: Mapping[str, Mapping[str, Note]] = field(default_factory=dict)  # by unit id
    line_notes: Mapping[tuple[str, ...], Note] = field(default_factory=dict)  # by BomEntry.key
    made: datetime = field(default_factory=lambda: datetime.now().astimezone())

    @classmethod
    def of(cls, model: PcbModel, variant: str, bom: Sequence[BomEntry], dnp: frozenset[str],
           state: PopulationState, unit: str | None = None) -> "Export":
        """unit: id of the one to export the progress of, if not the active one."""
        unit = unit or state.active_unit
        units = state.progress([d for entry in bom for d in entry.designators], dnp)
        return cls(model, variant, bom, state.unit_placed(unit), dnp, units, unit,
                   {u.id: state.unit_notes(u.id) for u in units}, state.line_notes)

    @property
    def active_notes(self) -> Mapping[str, Note]:
        """The notes on parts of the active unit."""
        return self.part_notes.get(self.active_unit, {})

    @property
    def unit_label(self) -> str:
        return next(u.label for u in self.units if u.id == self.active_unit)

    def to_place(self, designators: Sequence[str]) -> list[str]:
        return [d for d in designators if d not in self.placed and d not in self.dnp]

    def rows(self, shown: Collection[int] | None = None, skip_complete: bool = False) -> list[int]:
        """The rows to put in a file: all of them, or only those shown, and with or
        without those that have nothing left to place on either side."""
        return [i for i, entry in enumerate(self.bom)
                if (shown is None or i in shown)
                and not (skip_complete and not self.to_place(entry.designators))]

    def file_name(self, what: str) -> str:
        """For example "board_Low cost_BOM.csv"."""
        parts = [Path(self.model.board_name).stem or "board", what]
        if self.variant != NO_VARIANT:
            parts.insert(1, self.variant)
        return re.sub(r"[^\w.() -]", "_", "_".join(parts))


# ------------------------------------------------------------------ BOM as CSV

def _csv_text(text: str) -> str:
    """Text from the design files or a note as a CSV cell. Spreadsheets run a cell that starts with
    one of these as a formula: an apostrophe in front makes it plain text."""
    risky = text.startswith(("\t", "\r", "\n")) or text.lstrip().startswith(("=", "+", "-", "@"))
    return f"'{text}" if risky else text


def bom_csv(export: Export, rows: Sequence[int]) -> bytes:
    """In UTF-8 with a byte order mark, without which Excel takes it for ANSI."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Row", "Quantity", "Name", "Part Number", "Description", "Footprint",
                     "Top Refs", "Bottom Refs", "DNP Refs", "Variant",
                     "Placed or DNP", "To Place",
                     "Line Flag", "Line Note", "Part Flags and Notes"])
    for i in rows:
        entry = export.bom[i]
        dnp = [d for d in entry.designators if d in export.dnp]
        to_place = len(export.to_place(entry.designators))
        texts = (entry.comment, entry.part_number, entry.description, entry.footprint,
                 ", ".join(entry.top_refs), ", ".join(entry.bot_refs), ", ".join(dnp))
        writer.writerow([i + 1, entry.quantity, *map(_csv_text, texts), entry.variant_badge,
                         entry.quantity - to_place, to_place,
                         *map(_csv_text, _note_cells(export, entry))])
    return out.getvalue().encode("utf-8-sig")


def _note_cells(export: Export, entry: BomEntry) -> tuple[str, str, str]:
    """Flag and note of a BOM line, and those of its parts on the active unit."""
    line = export.line_notes.get(entry.key, Note())
    parts = part_notes_of(entry.designators, export.active_notes)
    return (line.flag and style(line.flag).label, line.text,
            "; ".join(f"{d}: {note.summary}" for d, note in parts))


# ------------------------------------------------------------------ HTML

def _page(title: str, css: str, body: str) -> str:
    """A page that loads nothing, whatever text from the design files got into it."""
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">\n'
        "<meta http-equiv=\"Content-Security-Policy\""
        " content=\"default-src 'none'; style-src 'unsafe-inline'\">\n"
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{html.escape(title)}</title>\n<style>{css}</style></head>\n"
        f"<body>\n{body}\n</body></html>\n"
    )


def _row(cells: Sequence[object], tag: str = "td") -> str:
    return "<tr>" + "".join(f"<{tag}>{html.escape(str(c))}</{tag}>" for c in cells) + "</tr>\n"


def _table(headings: Sequence[str], rows: Sequence[Sequence[object]]) -> str:
    return (f"<table><thead>{_row(headings, 'th')}</thead><tbody>\n"
            f"{''.join(map(_row, rows))}</tbody></table>\n")


def _time(when: datetime) -> str:
    return when.strftime("%Y-%m-%d %H:%M")


def _updated(text: str | None) -> str:
    """Local time of a unit's last change."""
    try:
        return _time(datetime.fromisoformat(text).astimezone()) if text else "—"
    except (ValueError, OSError):
        return text


_REPORT_CSS = """
@page { margin: 14mm }
body { font: 14px/1.4 "Segoe UI", system-ui, sans-serif; color: #111; max-width: 1000px;
  margin: 24px auto; padding: 0 16px }
h1 { font-size: 22px; margin: 0 0 8px }
h2 { font-size: 16px; margin: 24px 0 6px; break-after: avoid }
h3 { font-size: 14px; margin: 14px 0 4px; break-after: avoid }
table { border-collapse: collapse; width: 100% }
th, td { border: 1px solid #bbb; padding: 3px 7px; text-align: left; vertical-align: top;
  overflow-wrap: anywhere; white-space: pre-line }
th { background: #eee; white-space: nowrap }
tr { break-inside: avoid }
thead { display: table-header-group }
.active td { font-weight: bold }
@media print { body { font-size: 10pt; margin: 0; padding: 0; max-width: none } }
"""


def _issues_html(export: Export) -> str:
    """The notes on BOM lines, then those on the parts of each unit; the worst first."""
    def cells(note: Note) -> tuple[str, str, str]:
        return note.flag and style(note.flag).label, note.text, _updated(note.updated)

    row_of = {d: i for i, entry in enumerate(export.bom) for d in entry.designators}
    lines = [(i, entry, export.line_notes[entry.key]) for i, entry in enumerate(export.bom)
             if entry.key in export.line_notes]
    lines.sort(key=lambda line: -severity(line[2].flag))
    html_ = ["<h2>Issues and notes</h2>\n"]
    if lines:
        html_.append("<h3>BOM lines, for every unit</h3>\n" + _table(
            ("Row", "Name", "Part number", "Flag", "Note", "Updated"),
            [(i + 1, entry.comment, entry.part_number, *cells(note)) for i, entry, note in lines]))
    elsewhere = len(export.line_notes) - len(lines)
    if elsewhere:
        html_.append(f"<p>{count_text(elsewhere, 'more line note')} on parts that are not in the "
                     "BOM of this variant.</p>\n")
    without = []
    for unit in export.units:
        notes = export.part_notes.get(unit.id)
        if not notes:
            without.append(unit.label)
            continue
        rows = []
        for d in sorted(notes, key=lambda d: (-severity(notes[d].flag),
                                              row_of.get(d, len(export.bom)), d)):
            i = row_of.get(d)
            where = (i + 1, export.bom[i].comment) if i is not None else (
                "—", "not in the BOM" if d in export.model.designators else "not on this board")
            rows.append((d, *where, *cells(notes[d])))
        html_.append(f"<h3>{html.escape(unit.label)}: {count_text(unit.issues)}</h3>\n" + _table(
            ("Part", "Row", "Name", "Flag", "Note", "Updated"), rows))
    if without:
        html_.append(f"<p>No notes on parts of: {html.escape(', '.join(without))}</p>\n")
    return "".join(html_)


def report_html(export: Export) -> str:
    """The progress and the issues on every unit, and what is left to do on the active one."""
    model = export.model
    total = sum(e.quantity for e in export.bom)
    done = sum(u.done for u in export.units)

    def percent(part: int, whole: int) -> str:
        return f"{100 * part // whole if whole else 0}%"  # 100% only when complete

    units = "".join(
        _row((u.label, f"{u.done}/{total}", percent(u.done, total), u.issues,
              _updated(u.updated)))
        .replace("<tr>", '<tr class="active">' if u.id == export.active_unit else "<tr>", 1)
        for u in export.units
    )
    whole = total * len(export.units)
    incomplete, dnp = [], []
    for i, entry in enumerate(export.bom, 1):
        top, bottom = export.to_place(entry.top_refs), export.to_place(entry.bot_refs)
        if top or bottom:
            incomplete.append((i, entry.comment, entry.part_number, len(top) + len(bottom),
                               ", ".join(top), ", ".join(bottom)))
        left_out = [d for d in entry.designators if d in export.dnp]
        if left_out:
            dnp.append((i, entry.comment, entry.part_number, ", ".join(left_out)))
    label = html.escape(export.unit_label)
    body = (
        f"<h1>Progress: {html.escape(model.board_name)}</h1>\n"
        + "<table><tbody>\n"
        + _row(("Board file", f"{model.board_name} (SHA-256 {model.file_hash[:12]}…)"))
        + _row(("Variant", export.variant))
        + _row(("Generated", f"{_time(export.made)} (UTC{export.made:%z})"))
        + "</tbody></table>\n<h2>Units</h2>\n"
        "<table><thead>" + _row(("Unit", "Placed", "%", "Issues", "Last updated"), "th")
        + f"</thead><tbody>\n{units}"
        + (_row((f"Batch of {len(export.units)}", f"{done}/{whole}", percent(done, whole),
                 sum(u.issues for u in export.units), ""))
           if len(export.units) > 1 else "")
        + "</tbody></table>\n<p>Parts not fitted (DNP) count as placed.</p>\n"
        + _issues_html(export)
        + f"<h2>Still to place on {label}</h2>\n"
        + (_table(("Row", "Name", "Part number", "To place", "Top", "Bottom"), incomplete)
           if incomplete else f"<p>Nothing: {label} is complete.</p>\n")
        + "<h2>Do not place (DNP)</h2>\n"
        + (_table(("Row", "Name", "Part number", "Refs"), dnp) if dnp else "<p>None.</p>\n")
    )
    return _page(f"Progress: {model.board_name}", _REPORT_CSS, body)


# ------------------------------------------------------------------ assembly sheets

LABEL_MM = 1.9  # smallest text on the pictures, on paper
CAPTION_MM = 6.0  # height of the line above a picture


def sheet_sides(entry: BomEntry) -> list[tuple[str, str, list[str]]]:
    """(side, caption, refs) of each picture on a row's sheet."""
    sides = (("TOP", "Top side", entry.top_refs),
             ("BOTTOM", "Bottom side, seen from below", entry.bot_refs))
    return [side for side in sides if side[2]]


def picture_layout(model: PcbModel, count: int, width: float, height: float) -> tuple[float, bool]:
    """How to fit a row's pictures in a space (mm): (scale, whether they go side by side),
    whichever way they come out larger."""
    _x, _y, w, h = model.viewbox
    if not (w and h):
        return 1.0, False
    captions = CAPTION_MM * count
    stacked = min(width / w, (height - captions) / count / h)
    beside = min((width / count - 2) / w, (height - CAPTION_MM) / h)
    return max(stacked, beside, 0.1), beside > stacked


def _marked(note: Note) -> str:
    """A note with the character of its marker, which the checklist shows next to the part."""
    text = html.escape(note.summary).replace("\n", "<br>")
    return f"<b>[{html.escape(style(note.flag).mark)}]</b> {text}"


def sheet_heading(export: Export, row: int) -> str:
    """What the sheet of a BOM row says above the pictures. Plain enough for the rich text
    of Qt, which draws it on the PDF."""
    entry = export.bom[row]
    esc = html.escape

    def refs(designators: Sequence[str]) -> str:
        texts = []
        for d in designators:
            note = export.active_notes.get(d)
            flag = f"&nbsp;<b>[{esc(style(note.flag).mark)}]</b>" if note else ""
            if d in export.placed:
                texts.append(f'<span style="color:{PLACED_MARKER_COLOR}">☑&nbsp;{esc(d)}</span>{flag}')
            elif d in export.dnp:
                texts.append(f'<span style="color:{DNP_MARKER_COLOR}"><s>{esc(d)}</s>&nbsp;DNP</span>{flag}')
            else:
                texts.append(f"☐&nbsp;{esc(d)}{flag}")
        return " &nbsp; ".join(texts)

    quantity = str(entry.quantity)
    to_place = len(export.to_place(entry.designators))
    if to_place != entry.quantity:
        quantity += f" ({to_place} to place)"
    fields = [("Part number", esc(entry.part_number) or "—"), ("Quantity", quantity)]
    if entry.description:
        fields.append(("Description", esc(entry.description)))
    if entry.footprint:
        fields.append(("Footprint", esc(entry.footprint)))
    if entry.variant_note:
        fields.append(("Variant", esc(entry.variant_note.removeprefix("Variant: ")).replace("\n", "<br>")))
    fields += [(name, refs(designators)) for name, designators
               in (("Top", entry.top_refs), ("Bottom", entry.bot_refs)) if designators]
    line = export.line_notes.get(entry.key)
    if line:
        fields.append(("Line note", _marked(line)))
    parts = part_notes_of(entry.designators, export.active_notes)
    if parts:
        fields.append(("Part notes", "<br>".join(f"{esc(d)} {_marked(note)}" for d, note in parts)))
    where = [export.model.board_name, export.unit_label, _time(export.made)]
    if export.variant != NO_VARIANT:
        where.insert(1, export.variant)
    return (
        f"<p>{esc('  |  '.join(where))}</p>\n"
        f"<h1>{row + 1}. {esc(entry.comment)}</h1>\n<table>"
        + "".join(f"<tr><th>{name}</th><td>{text}</td></tr>\n" for name, text in fields)
        + "</table>\n"
    )


SHEET_HEADING_CSS = """
p { color: #555; font-size: 8pt }
h1 { font-size: 15pt }
th { color: #555; font-weight: normal; text-align: left; padding-right: 10px; white-space: nowrap }
td { font-size: 10pt }
"""

_SHEETS_CSS = SHEET_HEADING_CSS + """
@page { margin: 12mm }
body { font: 10pt/1.35 "Segoe UI", system-ui, sans-serif; color: #000; margin: 0 }
p, h1 { margin: 0 0 1mm }
th, td { vertical-align: top; padding-top: 0; padding-bottom: 0; overflow-wrap: anywhere }
section { break-after: page }
section:last-of-type { break-after: auto }
.beside { display: flex; justify-content: space-between }
figure { margin: 0; break-inside: avoid }
figcaption { height: 6mm; padding-top: 1.5mm; box-sizing: border-box; font-size: 8pt; color: #555 }
figure svg { display: block; max-width: 100% }
@media screen { section { width: 186mm; margin: 8mm auto; padding-bottom: 8mm;
  border-bottom: 1px solid #999 } }
"""
# Of a page with these margins: as wide as A4 and as high as Letter, to fit on both
_SHEET_WIDTH, _SHEET_HEIGHT = 186.0, 252.0


def _heading_height(heading: str) -> float:
    """Roughly the height (mm) of a sheet's heading, erring on the high side."""
    lines = 0
    for text in re.split(r"</tr>|<br>", heading):
        text = html.unescape(re.sub(r"<[^>]*>", "", text)).strip()
        lines += 1 + len(text) // 85
    return 14 + 4.9 * lines


def _svg_body(svg: str) -> str:
    """The contents of an SVG, less its <defs>."""
    svg = svg[svg.find(">") + 1:svg.rfind("</svg>")]
    return re.sub(r"<defs(?:\s*/>|.*?</defs>)", "", svg, flags=re.DOTALL)


def sheets_html(export: Export, rows: Sequence[int]) -> str:
    """A page to print for each of the rows."""
    model = export.model
    x, y, w, h = model.viewbox
    boards = {side: model.paper_board_svg(side) for side in
              dict.fromkeys(side for i in rows for side, _, _ in sheet_sides(export.bom[i]))}
    # The board is in the file once per side, and every picture refers to it
    defs = "".join(re.findall(r"<defs.*?</defs>", next(iter(boards.values()), ""), re.DOTALL)[:1])
    parts = [f'<svg width="0" height="0" style="position:absolute">{defs}<defs>']
    parts += [f'<g id="board-{side}">{_svg_body(svg)}</g>\n' for side, svg in boards.items()]
    parts.append("</defs></svg>\n")
    for i in rows:
        heading, sides = sheet_heading(export, i), sheet_sides(export.bom[i])
        room = max(_SHEET_HEIGHT - _heading_height(heading), 100)
        scale, beside = picture_layout(model, len(sides), _SHEET_WIDTH, room)
        parts.append(f'<section>\n{heading}<div class="{"beside" if beside else ""}">\n')
        for side, caption, refs in sides:
            selection = _svg_body(model.paper_selection_svg(
                side, refs, export.placed, export.dnp, LABEL_MM / scale))
            flip = f' transform="translate({2 * x + w:.4f} 0) scale(-1 1)"' if side == "BOTTOM" else ""
            parts.append(
                f'<figure><figcaption>{caption}</figcaption>'
                f'<svg width="{w * scale:.2f}mm" height="{h * scale:.2f}mm"'
                f' viewBox="{x} {y} {w} {h}"><g{flip}><use href="#board-{side}"/>'
                f"{selection}</g></svg></figure>\n"
            )
        parts.append("</div></section>\n")
    return _page(f"Assembly sheets: {model.board_name}", _SHEETS_CSS, "".join(parts))
