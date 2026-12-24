"""
main.py — Altium Assembly Tool: 2D PCB BOM viewer.
"""
from __future__ import annotations

import html
import re
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import NamedTuple


def _run_browser_mode(pcb_path: Path | None, port: int, host: str = "127.0.0.1",
                      token: str | None = None, board_folders: Iterable[Path] = ()) -> None:
    import threading
    import webbrowser
    from web_server import WebServer

    folders = [*board_folders, *([pcb_path.parent] if pcb_path is not None else [])]
    server = WebServer(port=port, host=host, token=token, board_folders=folders)
    url, others = server.links()

    if pcb_path is not None:
        print(f"Loading {pcb_path.name}…")
        try:
            server.load(pcb_path)
        except Exception as exc:
            print(f"Load error: {exc}", file=sys.stderr)
            sys.exit(1)

    print(f"Serving at {url}  (Ctrl-C to quit)", flush=True)
    if others:
        print("On other devices on the network, open:", *others, sep="\n  ")
        print("Anyone on the network who has the link can see and control this session, and\n"
              "the connection is not encrypted: use it on a network you trust.", flush=True)
    threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    server.run()


def _parse_args():
    import argparse

    parser = argparse.ArgumentParser(description="Altium Assembly Tool")
    parser.add_argument("file", nargs="?", help="PCB file to open (.PcbDoc)")
    parser.add_argument("--browser", action="store_true", help="Launch browser-based UI")
    parser.add_argument("--port", type=int, default=4321, help="Port for browser UI (default: 4321)")
    parser.add_argument("--host", default="127.0.0.1",
                        help="Address the browser UI listens on. Other devices on the network can "
                             "use it with 0.0.0.0, through a link with an access token "
                             "(default: 127.0.0.1, this computer only)")
    parser.add_argument("--token", help="Access token to use instead of a random one, at least "
                                        "16 characters")
    parser.add_argument("--boards-dir", type=Path, action="append", default=[], metavar="DIR",
                        help="Folder of boards to choose from in the browser UI; can be repeated. "
                             "With an access token, only these, the folder of FILE and uploaded "
                             "boards can be opened")
    args = parser.parse_args()
    if args.token is not None:
        from web_access import check_token
        try:
            check_token(args.token)
        except ValueError as exc:
            parser.error(f"--token: {exc}")
    for folder in args.boards_dir:
        if not folder.is_dir():
            parser.error(f"--boards-dir: {folder} is not a folder")
    return args


# Browser mode must work without PySide6 installed, so it is dispatched here,
# before the Qt imports below. Nothing above this point may import PySide6.
if __name__ == "__main__":
    _args = _parse_args()
    _pcb_path = Path(_args.file) if _args.file else None
    if _args.browser:
        _run_browser_mode(_pcb_path, _args.port, _args.host, _args.token, _args.boards_dir)
        sys.exit(0)

from PySide6.QtCore import (
    QEvent, QPoint, QRect, QRectF, QSettings, QSize, Qt, QThread, QTimer, QUrl, Signal,
)
from PySide6.QtGui import (
    QAbstractTextDocumentLayout,
    QAction,
    QActionGroup,
    QBrush,
    QColor,
    QDesktopServices,
    QIcon,
    QKeySequence,
    QPainter,
    QPixmap,
    QShortcut,
    QTextDocument,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStyle,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from bom_order import DEFAULT_ORDER, ORDERS, REMAINING, ordered
from exports import Export, bom_csv, report_html
from file_drop import DroppedFiles, FileDrop
from note_editor import NoteEditor, note_pixmap
from notes import Note, count_text, part_notes_of, row_tooltip, worst_flag
from pcb_model import (
    SEARCH_HIGHLIGHT_COLOR,
    SEARCH_LABEL_LIMIT,
    SELECT_HIGHLIGHT_COLOR,
    BomEntry,
    PcbModel,
    Variant,
    parse_prjpcb_variants,
    sibling_project,
)
from pcb_viewer import DetailsCard, PartDetails, PcbViewer, rich_tooltip
from population_state import BoardCheck, PopulationState, UnitProgress, set_aside
from sheets_pdf import PAGE_SIZES, save_pdf
from widgets import FlowBar, FlowLayout, NoWheelComboBox, ToggleButton
from window_layout import WindowLayout, read_bool
from app_paths import app_dir

ICON_PATH = app_dir() / "assets" / "icon.svg"


class PcbLoadWorker(QThread):
    """Loads a PcbModel on a background thread to keep the UI responsive."""

    progress = Signal(int, str)     # (percent, message)
    finished_ok = Signal(object)    # PcbModel
    finished_err = Signal(str, str) # (title, message)

    def __init__(self, path: Path) -> None:
        super().__init__()
        self._path = path

    def run(self) -> None:
        try:
            model = PcbModel.load(self._path, progress=self.progress.emit)
            self.finished_ok.emit(model)
        except FileNotFoundError as exc:
            self.finished_err.emit("File Not Found", str(exc))
        except ValueError as exc:
            self.finished_err.emit("No PCB Found", str(exc))
        except Exception as exc:
            self.finished_err.emit("Load Error", f"Failed to parse file:\n{exc}")

_COLOR_PLACED_ALL  = QColor(60, 180, 60)   # whole row complete
_COLOR_PLACED_CELL = QColor(100, 210, 100) # single side complete



def _apply_row_colors(
    table: "QTableWidget",
    row: int,
    top_refs: list[str],
    bot_refs: list[str],
    visible: list[str],
    placed: frozenset[str],
    dnp: frozenset[str] = frozenset(),
) -> None:
    effective = placed | dnp
    all_done  = bool(visible)   and all(d in effective for d in visible)
    top_done  = bool(top_refs)  and all(d in effective for d in top_refs)
    bot_done  = bool(bot_refs)  and all(d in effective for d in bot_refs)
    row_brush  = QBrush(_COLOR_PLACED_ALL)
    cell_brush = QBrush(_COLOR_PLACED_CELL)
    none_brush = QBrush()
    if all_done:
        for col in range(8):
            item = table.item(row, col)
            if item:
                item.setBackground(row_brush)
    else:
        for col in range(6):
            item = table.item(row, col)
            if item:
                item.setBackground(none_brush)
        item6 = table.item(row, 6)
        item7 = table.item(row, 7)
        if item6:
            item6.setBackground(cell_brush if top_done else none_brush)
        if item7:
            item7.setBackground(cell_brush if bot_done else none_brush)


def _normalize_text(text: str) -> str:
    """Strip all non-alphanumeric characters and convert to lowercase."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


# (lower-cased, normalised) text of a group of fields
_SearchText = tuple[str, str]


def _search_text(fields: list[str]) -> _SearchText:
    """Fields are newline-joined: a search term never contains whitespace, so a
    match cannot span across field boundaries."""
    return (
        "\n".join(f.lower() for f in fields),
        "\n".join(_normalize_text(f) for f in fields),
    )


def _entry_search_texts(entry: BomEntry, notes: Iterable[Note] = (),
                        ) -> tuple[_SearchText, _SearchText, _SearchText]:
    """Precomputed search data of a BOM entry: name, part numbers and notes, designators."""
    return (
        _search_text([entry.comment]),
        _search_text([entry.part_number, entry.extra_text, *(w for n in notes for w in n.words)]),
        _search_text(entry.designators),
    )


def _query_terms(query: str) -> list[_SearchText]:
    return [(term, _normalize_text(term)) for term in query.lower().split()]


def _entry_matches(texts: tuple[_SearchText, _SearchText, _SearchText],
                   terms: list[_SearchText],
                   search_sn: bool = True,
                   search_refs: bool = True) -> bool:
    """Multi-term, case-insensitive, punctuation-flexible search.

    Searches name (comment), and optionally part_number/extra_text/notes and
    designators, using the output of _entry_search_texts and _query_terms.
    """
    name, part_numbers, refs = texts
    groups = [name]
    if search_sn:
        groups.append(part_numbers)
    if search_refs:
        groups.append(refs)
    return all(
        any(term in low or (norm_term and norm_term in norm) for low, norm in groups)
        for term, norm_term in terms
    )


class _PlacementStep(NamedTuple):
    """One undo/redo step: a single toggled part, or the parts placed by Place Row."""
    designators: tuple[str, ...]
    whole_row: bool = False  # placed by Place Row, rather than toggled


def _parts_text(designators: Iterable[str], comment: str) -> str:
    """Short description of parts of one BOM row, e.g. "6 × 10k (R1…R6)"."""
    refs = list(designators)
    shown = ", ".join(refs) if len(refs) <= 2 else f"{refs[0]}…{refs[-1]}"
    return f"{len(refs)} × {comment} ({shown})"


# Colour-blind-safe (Okabe-Ito), matching the board's placed/DNP markers.
_PLACED_TEXT_COLOR = "#00c489"
_DNP_TEXT_COLOR = "#ff7a33"
_VARIANT_BADGE_COLOR = "#E69F00"  # also Okabe-Ito; not used on the board


def _badge_pixmap(text: str, ratio: float) -> QPixmap:
    """A small label shown before the name of a row the variant changes."""
    size = QSize(28, 14)
    pixmap = QPixmap(size * ratio)
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(_VARIANT_BADGE_COLOR))
    rect = QRect(QPoint(0, 0), size)
    painter.drawRoundedRect(rect, 3, 3)
    font = painter.font()
    font.setPixelSize(10)
    font.setBold(True)
    painter.setFont(font)
    painter.setPen(QColor("#1e1e1e"))
    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
    painter.end()
    return pixmap


def _row_pixmap(badge: str, flag: str | None, ratio: float) -> QPixmap | None:
    """What goes before the name of a row: the marker of its worst note (flag None: it has
    none) and the variant badge."""
    if flag is None:
        return _badge_pixmap(badge, ratio) if badge else None
    pixmap = QPixmap(QSize(18 + 28 * bool(badge), 16) * ratio)
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.drawPixmap(0, 0, note_pixmap(flag, 16, ratio))
    if badge:
        painter.drawPixmap(18, 1, _badge_pixmap(badge, ratio))
    painter.end()
    return pixmap


def _refs_html(refs: list[str], placed: frozenset[str], dnp: frozenset[str] = frozenset()) -> str:
    parts = []
    for d in refs:
        text = html.escape(d)
        if d in placed:
            parts.append(f'<span style="color:{_PLACED_TEXT_COLOR};font-weight:bold">{text}</span>')
        elif d in dnp:
            parts.append(f'<span style="color:{_DNP_TEXT_COLOR}">{text}</span>')
        else:
            parts.append(text)
    return ", ".join(parts)


class _HtmlDelegate(QStyledItemDelegate):
    """Renders HTML markup stored in the DisplayRole of table cells."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        # Reused across paint/sizeHint calls — constructing a QTextDocument per
        # cell is a hotspot when resizing rows on large BOMs.
        self._doc = QTextDocument()
        # (html, width, font) → size: most cells are unchanged between row-height passes
        self._size_cache: dict[tuple[str, int, str], QSize] = {}

    def paint(self, painter, option, index) -> None:
        opt = type(option)(option)
        self.initStyleOption(opt, index)
        style = opt.widget.style() if opt.widget else QApplication.style()
        # Draw background / selection highlight without text
        opt.text = ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        # Draw HTML text on top
        doc = self._doc
        doc.setDefaultFont(opt.font)
        doc.setHtml(index.data(Qt.ItemDataRole.DisplayRole) or "")
        doc.setTextWidth(opt.rect.width())
        painter.save()
        painter.translate(opt.rect.left(), opt.rect.top())
        painter.setClipRect(QRectF(0, 0, opt.rect.width(), opt.rect.height()))
        ctx = QAbstractTextDocumentLayout.PaintContext()
        doc.documentLayout().draw(painter, ctx)
        painter.restore()

    def sizeHint(self, option, index) -> QSize:
        text = index.data(Qt.ItemDataRole.DisplayRole) or ""
        width = max(option.rect.width(), 1)
        key = (text, width, option.font.key())
        size = self._size_cache.get(key)
        if size is None:
            doc = self._doc
            doc.setDefaultFont(option.font)
            doc.setHtml(text)
            doc.setTextWidth(width)
            size = QSize(int(doc.idealWidth()), max(int(doc.size().height()), 20))
            if len(self._size_cache) >= 20000:  # bound growth while a column is dragged
                self._size_cache.clear()
            self._size_cache[key] = size
        return size


# View sides, as pcb_model names them. In the BOTH view each has a pane, with this caption.
_SIDES = {"TOP": "Top", "BOTTOM": "Bottom — seen from below"}
BOTH = "BOTH"


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Altium Assembly Tool")
        self.setWindowIcon(QIcon(str(ICON_PATH)))

        self._model: PcbModel | None = None
        self._current_index: int = -1
        # The part that Enter in the filter box found: the only one highlighted, until something
        # else is to be. No row is selected then, and the DNP view is off
        self._found: str | None = None
        self._found_message: str = ""  # what the status bar says about it
        self._dnp_view: bool = False  # show every DNP part board-wide (not a single BOM row)
        # "TOP", "BOTTOM" or BOTH. What is "on the viewed side" follows it everywhere: with
        # BOTH, that is every part.
        self._view_side: str = "TOP"
        # The rows of _bom in the order shown, which is what every row index refers to.
        # Each entry: (BomEntry, visible_designators)
        self._active_bom: list[tuple[BomEntry, list[str]]] = []
        # Derived from _active_bom by _rebuild_active_bom
        self._row_of: dict[str, int] = {}  # designator → BOM row
        self._search_texts: list[tuple[_SearchText, _SearchText, _SearchText]] = []  # per row
        # (line note, part notes) of each row, as shown in the table and searched
        self._row_notes: list[tuple[Note | None, list[tuple[str, Note]]]] = []
        # Parts of the rows shown by an active search (None: no search, or no match)
        self._search_hits: list[str] | None = None
        self._search_row_count: int = 0
        self._stale_rows: set[int] = set()  # hidden rows whose height needs re-measuring
        self._worker: PcbLoadWorker | None = None
        self._progress_dlg: QProgressDialog | None = None
        self._closing: bool = False
        self._dropped = DroppedFiles()  # to open once the board dropped with them has loaded
        self._placement = PopulationState()
        self._dnp: frozenset[str] = frozenset()
        self._variants: dict[str, Variant] = {"[No Variations]": Variant()}
        self._variant = Variant()  # the active one; _dnp is its DNP set
        self._bom: list[BomEntry] = []  # the BOM as fitted under it, in designator order
        self._variant_note: str = ""  # what it substitutes, for status messages
        self._undo: list[_PlacementStep] = []
        self._redo: list[_PlacementStep] = []
        self._settings = QSettings("altium_assembly_tool", "Altium Assembly Tool")
        self._row_height_timer = QTimer(self)  # coalesces bursts of column resizes
        self._row_height_timer.setSingleShot(True)
        self._row_height_timer.setInterval(0)
        self._filter_timer = QTimer(self)  # debounces typing in the search box
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(120)

        self._build_ui()
        self._connect_signals()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        # Wrapping toolbar: a flow layout so controls reflow onto extra rows on
        # narrow windows instead of hiding behind a QToolBar overflow popup.
        toolbar_widget = QWidget()
        flow = FlowLayout(toolbar_widget)
        tb_policy = toolbar_widget.sizePolicy()
        tb_policy.setHeightForWidth(True)
        tb_policy.setVerticalPolicy(QSizePolicy.Policy.Minimum)
        toolbar_widget.setSizePolicy(tb_policy)
        # With still more rows of buttons, there would be no room left for the board
        toolbar_widget.setMinimumWidth(480)
        self.setMinimumHeight(550)

        self._btn_open = QToolButton()
        self._btn_open.setText("Open File")
        self._btn_open.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self._recent_menu = QMenu(self._btn_open)
        self._recent_menu.setToolTipsVisible(True)
        self._btn_open.setMenu(self._recent_menu)
        self._rebuild_recent_menu()
        self._btn_load_prjpcb = QPushButton("Load .PrjPcb")
        self._combo_variant = QComboBox()
        self._combo_variant.addItem("[No Variations]")
        self._combo_variant.setEnabled(False)
        self._combo_variant.setToolTip("Select PCB assembly variant defined in .PrjPcb")
        self._lbl_filename = QLabel("No file loaded")
        self._lbl_filename.setMinimumWidth(220)

        self._btn_prev_unit = QPushButton("◄")
        self._btn_prev_unit.setToolTip("Previous unit")
        self._combo_unit = NoWheelComboBox()
        self._combo_unit.setMinimumWidth(140)
        self._combo_unit.setMaximumWidth(280)
        self._combo_unit.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self._btn_next_unit = QPushButton("►")
        self._btn_next_unit.setToolTip("Next unit")
        for btn in (self._btn_prev_unit, self._btn_next_unit):
            btn.setFixedWidth(30)
        self._btn_new_unit = QPushButton("New Unit")
        self._btn_new_unit.setToolTip(
            "Start another board of this design, with nothing placed on it yet"
        )
        self._btn_rename_unit = QPushButton("Rename")
        self._btn_rename_unit.setToolTip("Rename this unit, for example to its serial number")
        self._btn_delete_unit = QPushButton("Delete")
        self._btn_delete_unit.setToolTip("Delete this unit and its progress")

        self._btn_prev = QPushButton("◄ Prev")
        self._btn_next = QPushButton("Next ►")
        self._btn_place_row = QPushButton("Place Row && Next")
        self._btn_place_row.setToolTip(
            "Mark every part of the selected BOM row on the viewed side as placed "
            "(DNP parts excluded), then go to the next unplaced row (Space)"
        )
        self._btn_next_unplaced = QPushButton("Next Unplaced")
        self._btn_next_unplaced.setToolTip(
            "Go to the next BOM row with parts still to place on the viewed side "
            "(N, or Shift+N for the previous one)"
        )
        self._lbl_step = QLabel("")
        self._lbl_step.setMinimumWidth(100)

        self._btn_fit = QPushButton("Fit View")
        self._btn_fit_sel = QPushButton("Fit Selection")
        self._btn_fit_sel.setToolTip(
            "Zoom to the components of the selected BOM row, or to the search matches"
        )

        self._btn_auto_zoom = ToggleButton("Auto Zoom")
        self._btn_auto_zoom.setToolTip("Automatically zoom to each BOM row as you step through")

        self._btn_labels = ToggleButton("Labels", checked=True)
        self._btn_labels.setToolTip(
            "Show designator labels on the selected row's components, or on the search "
            f"matches if there are no more than {SEARCH_LABEL_LIMIT}"
        )

        self._btn_notes = ToggleButton("Note Markers", checked=True)
        self._btn_notes.setToolTip(
            "Mark every part of this unit that has a note or issue flag on the board"
        )

        self._btn_silkscreen = ToggleButton("Silkscreen")
        self._btn_silkscreen.setToolTip("Show/hide silkscreen layer outlines and text overlay")

        self._btn_clear = QPushButton("Clear Selection")

        self._btn_dnp_view = ToggleButton("Show DNP")
        self._btn_dnp_view.setToolTip(
            "Highlight every part marked Do Not Fit (DNP) across the board — "
            "a quick check of parts that should not be fitted"
        )

        self._btn_save_state = QPushButton("Save State")
        self._btn_open_state = QPushButton("Open State")

        self._btn_auto_save = ToggleButton("Auto Save")
        self._btn_auto_save.setToolTip(
            "Automatically save progress to <board>.popstate.json after every change"
        )
        self._btn_auto_save.setChecked(
            read_bool(self._settings, "autoSave", False)
        )

        self._btn_export = QToolButton()
        self._btn_export.setText("Export")
        self._btn_export.setToolTip("Save the BOM, the progress or printable assembly sheets")
        self._btn_export.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._btn_export.setMenu(self._build_export_menu())

        self._btn_top_view = ToggleButton("Top Side", checked=True)

        self._btn_bottom_view = ToggleButton("Bottom Side")

        self._btn_both_view = ToggleButton("Both Sides")
        self._btn_both_view.setToolTip(
            "Show the top and the bottom next to each other. Place Row & Next, Next Unplaced "
            "and the Remaining order then count the parts of both"
        )
        if read_bool(self._settings, "bothSides", False):
            self._view_side = BOTH
            self._btn_both_view.setChecked(True)

        self._view_side_group = QButtonGroup(self)
        self._view_side_group.addButton(self._btn_top_view)
        self._view_side_group.addButton(self._btn_bottom_view)
        self._view_side_group.addButton(self._btn_both_view)
        self._view_side_group.setExclusive(True)

        def _section(label: str) -> None:
            lbl = QLabel(label)
            lbl.setStyleSheet(
                "QLabel { color: #999; font-size: 9px; font-weight: bold;"
                " padding: 0 4px 0 6px; }"
            )
            flow.addWidget(lbl)

        for w in (self._btn_open, self._btn_load_prjpcb, self._combo_variant, self._lbl_filename):
            flow.addWidget(w)

        _section("Unit")
        for w in (self._btn_prev_unit, self._combo_unit, self._btn_next_unit,
                  self._btn_new_unit, self._btn_rename_unit, self._btn_delete_unit):
            flow.addWidget(w)
            w.setEnabled(False)

        _section("Steps")
        for w in (self._btn_prev, self._btn_next, self._btn_place_row,
                  self._btn_next_unplaced, self._lbl_step):
            flow.addWidget(w)

        _section("View")
        for w in (self._btn_fit, self._btn_fit_sel, self._btn_auto_zoom, self._btn_labels,
                  self._btn_notes, self._btn_silkscreen, self._btn_clear, self._btn_dnp_view):
            flow.addWidget(w)

        _section("Config")
        for w in (self._btn_save_state, self._btn_open_state, self._btn_auto_save,
                  self._btn_export):
            flow.addWidget(w)

        _section("Board Side")
        for w in (self._btn_top_view, self._btn_bottom_view, self._btn_both_view):
            flow.addWidget(w)

        self._btn_load_prjpcb.setEnabled(False)
        self._btn_prev.setEnabled(False)
        self._btn_next.setEnabled(False)
        self._btn_place_row.setEnabled(False)
        self._btn_next_unplaced.setEnabled(False)
        self._btn_fit.setEnabled(False)
        self._btn_fit_sel.setEnabled(False)
        self._btn_clear.setEnabled(False)
        self._btn_dnp_view.setEnabled(False)
        self._btn_save_state.setEnabled(False)
        self._btn_open_state.setEnabled(False)
        self._btn_export.setEnabled(False)
        self._btn_top_view.setEnabled(False)
        self._btn_bottom_view.setEnabled(False)
        self._btn_both_view.setEnabled(False)

        # What is wrong with the progress loaded for this board, if anything
        self._banner = QWidget()
        self._banner.setObjectName("banner")
        self._banner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._banner.setStyleSheet(
            "#banner { background: #E69F00; }"
            " #banner QLabel { color: #1e1e1e; font-weight: bold; }"
        )
        banner_layout = QHBoxLayout(self._banner)
        banner_layout.setContentsMargins(8, 4, 8, 4)
        self._lbl_banner = QLabel("")
        self._lbl_banner.setTextFormat(Qt.TextFormat.PlainText)
        self._lbl_banner.setWordWrap(True)
        self._btn_use_anyway = QPushButton("Use Anyway")
        self._btn_use_anyway.setToolTip("Keep this progress, as that of the board that is open")
        self._btn_start_fresh = QPushButton("Start Fresh")
        self._btn_start_fresh.setToolTip(
            "Start with nothing placed. The old progress file is kept as a backup "
            "(<board>.popstate.bak.json)"
        )
        self._btn_close_banner = QPushButton("✕")
        self._btn_close_banner.setToolTip("Close this message")
        self._btn_close_banner.setFixedWidth(30)
        banner_layout.addWidget(self._lbl_banner, 1)
        for btn in (self._btn_use_anyway, self._btn_start_fresh, self._btn_close_banner):
            banner_layout.addWidget(btn)
        self._banner.hide()

        # Central layout — wrapping toolbar on top, splitter below
        splitter = self._splitter = QSplitter(Qt.Orientation.Vertical)
        central = QWidget()
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)
        central_layout.addWidget(toolbar_widget)
        central_layout.addWidget(self._banner)
        central_layout.addWidget(splitter, 1)
        self.setCentralWidget(central)

        # Top: a PCB viewer for each side of the board, both shown by Both Sides
        self._panes = QSplitter(Qt.Orientation.Horizontal)
        self._panes.setChildrenCollapsible(False)
        self._viewers = {side: PcbViewer() for side in _SIDES}
        self._viewers["BOTTOM"].set_flip(True)
        for i, viewer in enumerate(self._viewers.values()):
            self._panes.addWidget(viewer)
            self._panes.setStretchFactor(i, 1)
        self._details = DetailsCard(self._viewers["TOP"])
        self._show_panes()

        # Bottom: BOM panel
        bottom_widget = QWidget()
        bottom_layout = QVBoxLayout(bottom_widget)
        bottom_layout.setContentsMargins(4, 4, 4, 4)

        bom_bar = FlowBar()  # wraps in a narrow window
        bom_header = bom_bar.flow
        bom_header.addWidget(QLabel("Bill of Materials"))
        self._btn_hide_fitted = ToggleButton("Hide Fitted")
        self._btn_hide_fitted.setToolTip(
            "Hide BOM rows where every part is already placed (or marked DNP)"
        )
        bom_header.addWidget(self._btn_hide_fitted)
        self._btn_issues_only = ToggleButton("Issues Only")
        self._btn_issues_only.setToolTip(
            "Show only BOM rows with a note or issue flag, on the row or on a part of this unit"
        )
        bom_header.addWidget(self._btn_issues_only)
        self._combo_order = NoWheelComboBox()
        for order, name in ORDERS.items():
            self._combo_order.addItem(name, order)
        self._combo_order.setToolTip(
            "Order of the BOM rows, which the steps and exports follow. Assembly order puts "
            "the lowest parts first; Remaining the rows with most left to place on the viewed side"
        )
        saved = self._combo_order.findData(self._settings.value("bomOrder", DEFAULT_ORDER))
        self._combo_order.setCurrentIndex(max(saved, 0))
        order_box = QWidget()  # keeps the label with its box
        order_layout = QHBoxLayout(order_box)
        order_layout.setContentsMargins(0, 0, 0, 0)
        order_layout.addWidget(QLabel("Order:"))
        order_layout.addWidget(self._combo_order)
        bom_header.addWidget(order_box)
        self._btn_resort = QPushButton("Re-sort")
        self._btn_resort.setToolTip(
            "Sort by what remains now. The rows stay where they are while you place parts"
        )
        self._btn_resort.setEnabled(self._combo_order.currentData() == REMAINING)
        bom_header.addWidget(self._btn_resort)
        self._search_box = QLineEdit()
        self._search_box.setPlaceholderText("Filter by ref, name, part number, note… (Enter finds a ref)")
        self._search_box.setToolTip(
            "Shows the BOM rows with this text. Type the whole designator of a part and press "
            "Enter to find it on the board: it switches to the side the part is on, and zooms to "
            "it. This works for parts that are not in the BOM too, such as test points"
        )
        self._search_box.setClearButtonEnabled(True)
        self._search_box.setMinimumWidth(160)
        self._search_box.setMaximumWidth(420)
        bom_header.addWidget(self._search_box)
        self._btn_search_sn = ToggleButton("Include PN", checked=True)
        self._btn_search_sn.setToolTip(
            "When checked, search includes Part Numbers (MPN, SKU), notes and issue flags. "
            "When unchecked, search matches Component Values & Designators only (e.g. 1R)."
        )
        bom_header.addWidget(self._btn_search_sn)
        self._btn_search_refs = ToggleButton("Include Refs", checked=True)
        self._btn_search_refs.setToolTip(
            "When checked, search includes component designators (R1, C3, U5…). "
            "Uncheck to search only by component value/name."
        )
        bom_header.addWidget(self._btn_search_refs)
        bottom_layout.addWidget(bom_bar)

        self._bom_table = QTableWidget(0, 8)
        self._bom_table.setHorizontalHeaderLabels(
            ["#", "QTY", "Placed", "To Place", "Name", "Part Number", "Top Refs", "Bottom Refs"]
        )
        hdr = self._bom_table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hdr.setStretchLastSection(True)
        for col, order in self._COLUMN_ORDERS.items():
            self._bom_table.horizontalHeaderItem(col).setToolTip(f"Click to order by {ORDERS[order]}")
        self._bom_table.verticalHeader().setVisible(False)
        # Row heights are managed by _resize_rows. ResizeToContents mode would re-measure
        # every row on every single cell change, even while signals are blocked.
        self._bom_table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self._bom_table.setWordWrap(True)
        self._bom_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._bom_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._bom_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._bom_table.setAlternatingRowColors(True)
        self._bom_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        _html_delegate = _HtmlDelegate(self._bom_table)
        self._bom_table.setItemDelegateForColumn(6, _html_delegate)
        self._bom_table.setItemDelegateForColumn(7, _html_delegate)
        bottom_layout.addWidget(self._bom_table)

        splitter.addWidget(self._panes)
        splitter.addWidget(bottom_widget)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes(WindowLayout.SPLIT)

        self._lbl_auto_save_error = QLabel("")
        self._lbl_auto_save_error.setStyleSheet("color: #D55E00; font-weight: bold;")
        self.statusBar().addPermanentWidget(self._lbl_auto_save_error)
        self._lbl_progress = QLabel("")
        self.statusBar().addPermanentWidget(self._lbl_progress)
        self.statusBar().showMessage("Ready. Open a .PcbDoc file.")

        # Toggles remembered between sessions, unlike what belongs to a board (selection,
        # search text, DNP view, zoom)
        self._remembered = {
            "autoZoom": self._btn_auto_zoom,
            "labels": self._btn_labels,
            "noteMarkers": self._btn_notes,
            "silkscreen": self._btn_silkscreen,
            "hideFitted": self._btn_hide_fitted,
            "issuesOnly": self._btn_issues_only,
            "includePN": self._btn_search_sn,
            "includeRefs": self._btn_search_refs,
        }
        for key, button in self._remembered.items():
            button.setChecked(read_bool(self._settings, key, button.isChecked()))
        self._layout = WindowLayout(self, splitter, self._bom_table, self._settings)
        FileDrop(self, self._panes, self._refuse_files, self._open_files)

    def _build_export_menu(self) -> QMenu:
        menu = QMenu(self)
        for text, kind in (("BOM as CSV…", "csv"), ("Progress Report (HTML)…", "report"),
                           ("Assembly Sheets (PDF)…", "sheets")):
            menu.addAction(text).triggered.connect(lambda _checked=False, k=kind: self._on_export(k))
        menu.addSection("BOM and Assembly Sheets")
        self._act_only_shown = menu.addAction("Only Rows Shown in the Table")
        self._act_skip_complete = menu.addAction("Leave Out Completed Rows")
        for action in (self._act_only_shown, self._act_skip_complete):
            action.setCheckable(True)
        menu.addSection("Paper")
        self._paper_group = QActionGroup(self)
        for name in PAGE_SIZES:
            action = self._paper_group.addAction(name)
            action.setCheckable(True)
            action.setChecked(name == self._settings.value("paperSize", "A4"))
            menu.addAction(action)
        if self._paper_group.checkedAction() is None:
            self._paper_group.actions()[0].setChecked(True)
        self._paper_group.triggered.connect(
            lambda action: self._settings.setValue("paperSize", action.text()))
        return menu

    def _connect_signals(self) -> None:
        self._btn_open.clicked.connect(self._on_open_file)
        self._btn_load_prjpcb.clicked.connect(self._on_load_prjpcb)
        self._combo_unit.currentIndexChanged.connect(self._on_unit_picked)
        self._btn_prev_unit.clicked.connect(lambda: self._on_step_unit(-1))
        self._btn_next_unit.clicked.connect(lambda: self._on_step_unit(1))
        self._btn_new_unit.clicked.connect(self._on_new_unit)
        self._btn_rename_unit.clicked.connect(self._on_rename_unit)
        self._btn_delete_unit.clicked.connect(self._on_delete_unit)
        self._btn_use_anyway.clicked.connect(self._on_use_anyway)
        self._btn_start_fresh.clicked.connect(self._on_start_fresh)
        self._btn_close_banner.clicked.connect(self._banner.hide)
        self._btn_prev.clicked.connect(self._on_prev)
        self._btn_next.clicked.connect(self._on_next)
        self._btn_place_row.clicked.connect(self._on_place_row)
        self._btn_next_unplaced.clicked.connect(lambda: self._on_step_unplaced(1))
        # Shortcuts run before the focused widget sees the key, so Space neither presses
        # a focused button nor reaches the table, and a box (which takes any key for a search
        # in its list) does not swallow Ctrl+Z. Text fields still get theirs.
        place_row = QShortcut(QKeySequence(Qt.Key.Key_Space), self, self._on_place_row)
        place_row.setAutoRepeat(False)  # holding the key must not run through the BOM
        QShortcut(QKeySequence("N"), self, lambda: self._on_step_unplaced(1))
        QShortcut(QKeySequence("Shift+N"), self, lambda: self._on_step_unplaced(-1))
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, self._on_escape)
        QShortcut(QKeySequence("Ctrl+0"), self, self._fit_view)
        for keys, action in ((QKeySequence.StandardKey.Undo, self._undo_toggle),
                             (QKeySequence.StandardKey.Redo, self._redo_toggle)):
            shortcut = QShortcut(self)
            shortcut.setKeys(QKeySequence.keyBindings(keys))  # Redo has more than one
            shortcut.activated.connect(action)
        self._details.copy_requested.connect(self._on_copy_detail)
        self._details.note_requested.connect(self._on_edit_part_note)
        self._details.link_clicked.connect(lambda url: QDesktopServices.openUrl(QUrl(url)))
        self._btn_fit.clicked.connect(self._fit_view)
        self._btn_fit_sel.clicked.connect(self._zoom_to_selection)
        self._btn_auto_zoom.toggled.connect(self._on_auto_zoom_toggled)
        self._btn_labels.toggled.connect(lambda _checked: self._update_viewer())
        self._btn_notes.toggled.connect(lambda _checked: self._update_viewer())
        self._btn_clear.clicked.connect(self._on_clear_selection)
        self._btn_dnp_view.toggled.connect(self._on_dnp_view_toggled)
        self._btn_save_state.clicked.connect(self._on_save_state)
        self._btn_open_state.clicked.connect(self._on_open_state)
        self._btn_auto_save.toggled.connect(self._on_auto_save_toggled)
        for side, viewer in self._viewers.items():
            viewer.double_clicked_item.connect(
                lambda x, y, s=side: self._on_viewer_double_click(s, x, y))
            viewer.clicked_item.connect(lambda x, y, s=side: self._on_viewer_click(s, x, y))
        self._btn_top_view.clicked.connect(lambda: self._set_view_side("TOP"))
        self._btn_bottom_view.clicked.connect(lambda: self._set_view_side("BOTTOM"))
        self._btn_both_view.clicked.connect(lambda: self._set_view_side(BOTH))
        for key, button in self._remembered.items():
            button.toggled.connect(lambda checked, k=key: self._settings.setValue(k, checked))
        self._btn_hide_fitted.toggled.connect(self._on_filters_changed)
        self._btn_issues_only.toggled.connect(self._on_filters_changed)
        self._search_box.textChanged.connect(self._on_search_edited)
        self._search_box.returnPressed.connect(self._on_search_entered)
        self._filter_timer.timeout.connect(self._on_filters_changed)
        self._btn_search_sn.toggled.connect(self._on_filters_changed)
        self._btn_search_refs.toggled.connect(self._on_filters_changed)
        self._btn_silkscreen.toggled.connect(lambda _checked: self._update_viewer())
        self._combo_variant.currentTextChanged.connect(self._on_variant_changed)
        self._combo_order.currentIndexChanged.connect(self._on_order_changed)
        self._btn_resort.clicked.connect(self._reorder)
        self._bom_table.horizontalHeader().sectionClicked.connect(self._on_header_clicked)
        self._bom_table.currentCellChanged.connect(
            lambda row, *_: self._on_bom_row_changed(row)
        )
        self._bom_table.customContextMenuRequested.connect(self._on_bom_context_menu)
        self._bom_table.horizontalHeader().sectionResized.connect(
            lambda *_: self._row_height_timer.start()
        )
        self._row_height_timer.timeout.connect(self._resize_rows)

    # ------------------------------------------------------------------
    # Signal handlers
    # ------------------------------------------------------------------

    def _on_open_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open Altium PCB File",
            "",
            "Altium PCB Files (*.PcbDoc *.pcbdoc);;All Files (*)",
        )
        if path:
            self._load_file(Path(path))

    def _set_variants(self, default_name: str, variants: dict[str, Variant]) -> None:
        """Install a variant set in the combo without firing _on_variant_changed.
        The caller brings the BOM in line with it."""
        self._variants = variants
        self._combo_variant.blockSignals(True)
        self._combo_variant.clear()
        for name in variants.keys():
            self._combo_variant.addItem(name)
        self._combo_variant.setEnabled(len(variants) > 1)
        self._combo_variant.blockSignals(False)
        self._select_variant(default_name)

    def _select_variant(self, name: str) -> None:
        """Make a variant active, as _set_variants does."""
        self._combo_variant.blockSignals(True)
        self._combo_variant.setCurrentText(name)
        self._combo_variant.blockSignals(False)
        self._variant = self._variants.get(name, Variant())
        self._dnp = self._model.dnp_parts(self._variant) if self._model else frozenset()

    def _on_variant_changed(self, variant_name: str) -> None:
        if not variant_name or self._model is None:
            return
        self._select_variant(variant_name)
        self._show_variant()
        self._record_variant(variant_name)
        self.statusBar().showMessage(f"Variant: {variant_name}  |  {self._variant_summary()}")

    def _record_variant(self, name: str) -> None:
        """Store the variant the user picked with the progress."""
        self._placement.set_variant(name)
        if self._placement.is_modified:  # not before a build has begun
            self._auto_save_if_enabled()

    def _variant_summary(self) -> str:
        summary = f"{len(self._dnp)} DNP component(s)"
        return f"{summary}  |  {self._variant_note}" if self._variant_note else summary

    def _show_variant(self) -> None:
        """Bring the BOM and the board in line with a newly selected variant."""
        if self._model is None:
            return
        self._forget_found()
        bom, self._variant_note = self._model.apply_variant(self._variant)
        if bom is self._bom and self._combo_order.currentData() != REMAINING:
            # Same rows, only the DNP parts differ
            self._update_viewer()
            self._update_bom_colors()
            return
        self._rebuild_active_bom(keep_view=True)
        self._update_viewer()
        self._update_progress()

    def _on_load_prjpcb(self) -> None:
        default_dir = ""
        if self._model and self._model.filepath:
            default_dir = str(self._model.filepath.parent)
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open Altium Project File",
            default_dir,
            "Altium Project Files (*.PrjPcb *.prjpcb);;All Files (*)",
        )
        if path:
            self._load_project(Path(path))

    def _load_project(self, path: Path) -> None:
        """Take the variants from a project file."""
        try:
            selected_var, variants = parse_prjpcb_variants(path)
            saved_var = self._placement.variant
            note = ""
            if saved_var in variants and saved_var != "[No Variations]":
                selected_var = saved_var  # the one this build is for
            elif saved_var and saved_var != "[No Variations]":
                note = f"  |  WARNING: the progress was saved for {saved_var}, not in this project"
            self._set_variants(selected_var, variants)
            self._show_variant()
            if len(variants) > 1:
                self._record_variant(selected_var)
            self.statusBar().showMessage(
                f"Loaded {path.name} (Variant: {selected_var})"
                f"  |  {self._variant_summary()}{note}"
            )
        except Exception as exc:
            self._show_error("PrjPcb Load Error", f"Failed to parse file:\n{exc}")

    def _refuse_files(self, files: DroppedFiles) -> str:
        """Why files dragged onto the window can't be opened now, or ""."""
        if self._worker is not None:
            return "Another board is still loading."
        if self._model is None and not files.board:
            return "Open a board first, then its project or progress."
        return ""

    def _open_files(self, files: DroppedFiles) -> None:
        """Open files dropped on the window: the board first, then what goes with it."""
        if files.board:
            self._load_file(files.board, files)
        else:
            self._open_companions(files)

    def _open_companions(self, files: DroppedFiles) -> None:
        """Open the project, and then the progress, which may be for one of its variants."""
        if files.state and not self._confirm_discard_unsaved():
            return
        if files.project:
            self._load_project(files.project)
        if files.state:
            self._load_state(files.state)
        if files.ignored:
            message = self.statusBar().currentMessage()
            self.statusBar().showMessage(f"{message}  |  {files.ignored_note}")

    def open_at_start(self, path: Path | None) -> None:
        """Open the board given on the command line, or else the last one if the user wants
        that and it still exists."""
        if path is None and read_bool(self._settings, "reopenLast", False):
            recent = self._recent_files()
            if recent and Path(recent[0]).is_file():
                path = Path(recent[0])
            elif recent:
                self.statusBar().showMessage(f"The last board no longer exists: {recent[0]}")
        if path is not None:
            self._load_file(path)

    def _load_file(self, path: Path, dropped: DroppedFiles = DroppedFiles()) -> None:
        """Load a board, and then the files dropped with it."""
        if self._worker is not None:
            # Open File is disabled during a load, but a file dialog or recent-files
            # menu that was already open when the load started still lands here.
            self.statusBar().showMessage("Another board is still loading.")
            return
        if not self._confirm_discard_unsaved():
            return
        self._dropped = dropped
        self._progress_dlg = QProgressDialog(f"Loading {path.name}…", None, 0, 100, self)
        self._progress_dlg.setWindowTitle("Loading PCB")
        self._progress_dlg.setWindowModality(Qt.WindowModality.WindowModal)
        self._progress_dlg.setMinimumDuration(0)
        self._progress_dlg.setAutoClose(False)
        self._progress_dlg.setAutoReset(False)
        self._progress_dlg.setCancelButton(None)
        self._progress_dlg.setValue(0)

        self._btn_open.setEnabled(False)
        self.statusBar().showMessage(f"Loading {path.name}…")

        self._worker = PcbLoadWorker(path)
        self._worker.progress.connect(self._on_load_progress)
        self._worker.finished_ok.connect(self._on_load_ok)
        self._worker.finished_err.connect(self._on_load_err)
        # Release the worker only once the thread has actually finished —
        # dropping the last reference from the result handlers can destroy a
        # QThread that is still returning from run().
        self._worker.finished.connect(self._on_worker_finished)
        self._worker.start()

    def _on_worker_finished(self) -> None:
        worker = self._worker
        if worker is not None:
            self._worker = None
            worker.deleteLater()

    def _on_load_progress(self, pct: int, msg: str) -> None:
        dlg = self._progress_dlg
        if dlg is not None:
            dlg.setValue(pct)
            dlg.setLabelText(msg)

    def _on_load_ok(self, model: PcbModel) -> None:
        if self._closing:
            return
        if self._progress_dlg is not None:
            self._progress_dlg.close()
            self._progress_dlg = None
        self._btn_open.setEnabled(True)

        self._model = model
        self._forget_found()
        self._current_index = -1
        self._dnp_view = False
        self._btn_dnp_view.blockSignals(True)
        self._btn_dnp_view.setChecked(False)
        self._btn_dnp_view.blockSignals(False)
        if self._view_side != BOTH:
            self._view_side = "TOP"
            self._btn_top_view.setChecked(True)
        self._lbl_filename.setText(model.board_name)
        self._undo.clear()
        self._redo.clear()

        self._lbl_auto_save_error.clear()

        # Auto-load companion files sitting next to the board
        auto_notes = model.warnings + self._load_companion_files(model)

        self._details.close_card()
        for viewer in self._viewers.values():
            viewer.clear_layers()  # before the rebuild, which highlights an active search
        self._show_panes()
        self._rebuild_active_bom()
        self._update_viewer()
        QTimer.singleShot(0, self._fit_view)
        self._btn_load_prjpcb.setEnabled(True)
        self._btn_next_unplaced.setEnabled(True)
        self._btn_fit.setEnabled(True)
        self._btn_fit_sel.setEnabled(True)
        self._btn_clear.setEnabled(True)
        self._btn_dnp_view.setEnabled(True)
        self._btn_save_state.setEnabled(True)
        self._btn_open_state.setEnabled(True)
        self._btn_export.setEnabled(True)
        self._btn_top_view.setEnabled(True)
        self._btn_bottom_view.setEnabled(True)
        self._btn_both_view.setEnabled(True)
        self._update_navigation()
        self._update_progress()
        self._add_recent_file(model.filepath)
        if self._variant_note:
            auto_notes.append(self._variant_note)
        msg = f"Loaded {model.board_name}  |  {len(self._active_bom)} BOM groups"
        if auto_notes:
            msg += "  |  " + ", ".join(auto_notes)
        self.statusBar().showMessage(msg)
        dropped, self._dropped = self._dropped, DroppedFiles()
        self._open_companions(dropped)

    def _load_companion_files(self, model: PcbModel) -> list[str]:
        """Load sibling .PrjPcb (variants) and .popstate.json (progress) if present, and show
        the banner if there is something wrong with the progress.

        Returns human-readable notes about what was loaded or could not be read.
        """
        notes: list[str] = []
        warnings: list[str] = []
        self._banner.hide()
        # Drop the previous board's variants; a sibling project replaces them below
        self._set_variants("[No Variations]", {"[No Variations]": Variant()})
        self._placement.clear()
        if model.filepath is None:
            return notes
        project = ""
        sibling = sibling_project(model.filepath)
        if sibling is not None:
            try:
                self._set_variants(*parse_prjpcb_variants(sibling))
                project = sibling.name
            except Exception:
                pass
        state_path = model.filepath.with_suffix(".popstate.json")
        if state_path.exists():
            try:
                self._placement.load(state_path)
                notes.append(f"auto-loaded progress from {state_path.name}")
            except (OSError, ValueError) as exc:
                notes.append(f"progress file {state_path.name} could not be read")
                warnings.append(
                    f"Could not read {state_path.name}, starting with no progress "
                    f"(the next save replaces it and keeps a backup): {exc}"
                )
        check = self._attach_placement()
        if project:
            notes.insert(0, f"auto-loaded DNP ({check.variant}) from {project}")
        if check.warnings:
            notes.append("WARNING: " + " ".join(check.warnings))
        self._show_banner(warnings + check.warnings, check.board_changed)
        return notes

    def _attach_placement(self) -> BoardCheck:
        """Check new or just loaded progress against the board, and select its variant.
        The caller refreshes the views."""
        model = self._model
        check = self._placement.attach(
            model.board_name, model.file_hash, model.designators,
            list(self._variants), self._combo_variant.currentText(),
        )
        self._select_variant(check.variant)
        return check

    def _show_banner(self, warnings: list[str], board_changed: bool = False) -> None:
        """Show what is wrong with the loaded progress, or nothing if there are no warnings.
        board_changed: also ask whether to use it."""
        self._lbl_banner.setText(" ".join(warnings))
        self._btn_use_anyway.setVisible(board_changed)
        self._btn_start_fresh.setVisible(board_changed)
        self._banner.setVisible(bool(warnings))

    def _on_use_anyway(self) -> None:
        """Take progress saved for another version of the board as that of this one."""
        self._banner.hide()
        self._placement.set_board(self._model.board_name, self._model.file_hash)
        self._placement.is_modified = True
        self._auto_save_if_enabled()
        self.statusBar().showMessage("Using the saved progress for this board")

    def _on_start_fresh(self) -> None:
        """Drop progress saved for another version of the board, keeping its file."""
        if not self._confirm_discard_unsaved():
            return
        state_path = self._model.filepath.with_suffix(".popstate.json")
        kept = ""
        try:
            if state_path.exists():
                kept = f" — the old progress is kept in {set_aside(state_path).name}"
        except OSError as exc:
            self._show_error("Start Fresh Error", f"Failed to keep the old file:\n{exc}")
            return
        self._placement.clear()
        self._attach_placement()
        self._banner.hide()
        self._show_other_placement()
        self.statusBar().showMessage(f"Started with nothing placed{kept}")

    def _show_other_placement(self) -> None:
        """Bring everything in line after the placed set was swapped for another one."""
        self._undo.clear()  # its steps are about the other one
        self._redo.clear()
        self._forget_found()
        self._update_viewer()
        self._update_bom_colors()

    # ------------------------------------------------------------------
    # Units of the build
    # ------------------------------------------------------------------

    def _change_units(self, change: Callable[[], None]) -> bool:
        """Add, rename, delete or select a unit. Returns False if it can't be done."""
        before = self._placement.active_unit
        try:
            change()
        except ValueError as exc:
            self._show_error("Unit Error", f"Not done: {exc}.")
            return False
        if self._placement.active_unit != before:
            self._show_other_placement()
        else:
            self._update_progress()
        self._auto_save_if_enabled()
        self.setFocus()  # else ↑ and ↓, which step the BOM, would switch units in the box
        return True

    def _on_unit_picked(self, index: int) -> None:
        unit_id = self._combo_unit.itemData(index)
        if unit_id is not None and self._change_units(
                lambda: self._placement.select_unit(unit_id)):
            self.statusBar().showMessage(f"Unit: {self._placement.active_label}")

    def _on_step_unit(self, step: int) -> None:
        self._combo_unit.setCurrentIndex(self._combo_unit.currentIndex() + step)

    def _on_new_unit(self) -> None:
        label, ok = QInputDialog.getText(
            self, "New Unit", "Name or serial number of the new unit:",
            text=self._placement.next_label(),
        )
        if ok and self._change_units(lambda: self._placement.add_unit(label)):
            self.statusBar().showMessage(f"New unit: {self._placement.active_label}")

    def _on_rename_unit(self) -> None:
        unit_id = self._placement.active_unit
        label, ok = QInputDialog.getText(
            self, "Rename Unit", "Name or serial number of this unit:",
            text=self._placement.active_label,
        )
        if ok and self._change_units(lambda: self._placement.rename_unit(unit_id, label)):
            self.statusBar().showMessage(f"Renamed to {self._placement.active_label}")

    def _on_delete_unit(self) -> None:
        unit_id, label = self._placement.active_unit, self._placement.active_label
        notes = len(self._placement.part_notes)
        resp = QMessageBox.question(
            self, "Delete Unit",
            f"Delete {label} and its progress ({len(self._placement.placed)} parts placed"
            f"{', ' + count_text(notes, 'note') if notes else ''})? "
            "This cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if resp == QMessageBox.StandardButton.Yes and self._change_units(
                lambda: self._placement.delete_unit(unit_id)):
            self.statusBar().showMessage(
                f"Deleted {label} — now on {self._placement.active_label}")

    def _update_unit_controls(self, units: list[UnitProgress], total: int) -> None:
        combo = self._combo_unit
        texts = [f"{u.label} — {100 * u.done // total if total else 0}%"
                 + (f" — {count_text(u.issues)}" if u.issues else "") for u in units]
        combo.blockSignals(True)
        if [combo.itemData(i) for i in range(combo.count())] != [u.id for u in units]:
            combo.clear()
            for unit, text in zip(units, texts):
                combo.addItem(text, unit.id)
        for i, text in enumerate(texts):
            if combo.itemText(i) != text:
                combo.setItemText(i, text)
        index = combo.findData(self._placement.active_unit)
        combo.setCurrentIndex(index)
        combo.blockSignals(False)
        combo.setToolTip(f"Unit {index + 1} of {len(units)}: {self._placement.active_label}")
        for widget in (combo, self._btn_new_unit, self._btn_rename_unit):
            widget.setEnabled(True)
        self._btn_prev_unit.setEnabled(index > 0)
        self._btn_next_unit.setEnabled(index < len(units) - 1)
        self._btn_delete_unit.setEnabled(len(units) > 1)

    def _on_load_err(self, title: str, message: str) -> None:
        if self._closing:
            return
        if self._progress_dlg is not None:
            self._progress_dlg.close()
            self._progress_dlg = None
        self._btn_open.setEnabled(True)
        self.statusBar().showMessage("Load failed.")
        self._show_error(title, message)

    def _visible_row_from(self, step: int, start: int | None = None,
                          accept: Callable[[int], object] | None = None) -> int | None:
        """Nearest unhidden BOM row before (step=-1) or after (step=1) the current one
        (or `start`), optionally only counting rows for which accept(row) is true."""
        row = (self._current_index if start is None else start) + step
        while 0 <= row < len(self._active_bom):
            if not self._bom_table.isRowHidden(row) and (accept is None or accept(row)):
                return row
            row += step
        return None

    def _flush_search(self) -> None:
        """Apply a search still waiting on the typing debounce."""
        if self._filter_timer.isActive():
            self._apply_row_filters()

    def _on_prev(self) -> None:
        self._flush_search()
        row = self._visible_row_from(-1)
        if row is not None:
            self._select_row(row)
        else:
            self._leave_found()

    def _on_next(self) -> None:
        self._flush_search()
        row = self._visible_row_from(1)
        if row is not None:
            self._select_row(row)
        else:
            self._leave_found()

    def _unplaced_on_side(self, row: int) -> list[str]:
        """Parts of a BOM row still to be placed on the viewed side (DNP excluded)."""
        if self._model is None:
            return []
        return self._to_place(self._active_bom[row][0])

    def _to_place(self, entry: BomEntry) -> list[str]:
        done = self._placement.placed
        hidden = self._model.hidden_designators_for_side(self._view_side)
        return [d for d in entry.designators
                if d not in done and d not in self._dnp and d not in hidden]

    def _unplaced_row_from(self, step: int, start: int | None = None) -> int | None:
        self._flush_search()
        return self._visible_row_from(step, start, self._unplaced_on_side)

    def _on_step_unplaced(self, step: int) -> None:
        """Go to the next (step=1) or previous (step=-1) row with unplaced parts."""
        if self._model is None:
            return
        row = self._unplaced_row_from(step)
        if row is None:
            self._leave_found()
            where = "below" if step > 0 else "above"
            self.statusBar().showMessage(f"No more unplaced rows {where}{self._on_side}")
            return
        self._select_row(row)
        self.statusBar().showMessage(
            f"Step {row + 1} of {len(self._active_bom)}: {self._active_bom[row][0].comment}"
            f" — {len(self._unplaced_on_side(row))} to place{self._on_side}"
        )

    def _on_place_row(self) -> None:
        """Mark the current row's parts on the viewed side placed, then advance."""
        self._leave_found()
        row = self._current_index
        if self._model is None or self._dnp_view or row < 0:
            return
        comment = self._active_bom[row][0].comment
        parts = self._unplaced_on_side(row)
        if parts:
            self._record_step(_PlacementStep(tuple(parts), whole_row=True))
            msg = f"Placed {_parts_text(parts, comment)}"
        else:
            msg = f"Nothing left to place in {comment}{self._on_side}"
        self.statusBar().showMessage(msg + self._set_row_placed(row, parts, True))

    def _set_row_placed(self, row: int, parts: Iterable[str], placed: bool) -> str:
        """Set parts of one row as a single change, then select the row or, when placing,
        the next unplaced one. Returns the "next" part of the status message.

        On undo and redo, parts may be in other rows too, if the variant has changed since."""
        if parts:
            self._placement.set_placed(parts, placed)
            for r in sorted({row, *(self._row_of[d] for d in parts)}):
                self._update_bom_row(r)
        target, note = row, ""
        if placed:
            following = self._unplaced_row_from(1, row)
            if following is None:
                note = f" — no more unplaced rows below{self._on_side}"
            else:
                target = following
                note = f" — next: {self._active_bom[following][0].comment}"
        if target != self._current_index or self._dnp_view:
            self._select_row(target)
        else:
            self._update_viewer()
        if parts:
            self._auto_save_if_enabled()
        return note

    @property
    def _on_side(self) -> str:
        """Ends a message about the parts on the viewed side."""
        return "" if self._view_side == BOTH else " on this side"

    def _set_view_side(self, side: str) -> None:
        """View the "TOP", the "BOTTOM" or BOTH."""
        self._view_side = side
        self._settings.setValue("bothSides", side == BOTH)
        self._show_panes()
        self._update_viewer()
        self._show_search_status()
        QTimer.singleShot(0, self._auto_zoom_if_enabled)  # once the panes have their size

    def _shown_viewers(self) -> dict[str, PcbViewer]:
        """The viewer of each side that is viewed."""
        return {side: viewer for side, viewer in self._viewers.items()
                if self._view_side in (side, BOTH)}

    def _show_panes(self) -> None:
        """Show the viewers of the viewed side(s). A hidden one keeps its zoom."""
        shown = self._shown_viewers()
        both = len(shown) > 1
        focused = any(viewer.hasFocus() for viewer in self._viewers.values())
        for side, viewer in shown.items():
            viewer.set_caption(_SIDES[side] if both else "")
            viewer.show()
        if self._details.parent() not in shown.values():
            self._details.move_to(next(iter(shown.values())))
        for side, viewer in self._viewers.items():
            if side not in shown:
                if focused:  # else Qt gives it to the next widget, such as the filter box
                    next(iter(shown.values())).setFocus()
                viewer.hide()
        if both:
            self._panes.setSizes([1000, 1000])  # equal shares

    def _fit_view(self) -> None:
        for viewer in self._shown_viewers().values():
            viewer.fit_to_view()

    def _on_bom_row_changed(self, row: int) -> None:
        if not self._active_bom or row < 0 or row == self._current_index:
            return
        self._exit_dnp_view()
        self._forget_found()
        self._current_index = row
        self._update_navigation()
        self._update_viewer()
        self._auto_zoom_if_enabled()
        self._show_search_status()

    def _on_clear_selection(self) -> None:
        if self._model is None:
            return
        self._forget_found()
        self._deselect_row()
        self._update_viewer()
        self._auto_zoom_if_enabled()
        self._show_search_status()

    def _deselect_row(self) -> None:
        """Have neither a selected row nor the DNP view. The caller updates the viewer."""
        self._exit_dnp_view()
        self._current_index = -1
        self._bom_table.blockSignals(True)
        self._bom_table.clearSelection()
        self._bom_table.setCurrentCell(-1, -1)  # else re-clicking the same cell emits nothing
        self._bom_table.blockSignals(False)
        self._update_navigation()

    def _exit_dnp_view(self) -> None:
        """Leave the whole-board DNP view (without re-triggering its toggle handler)."""
        if not self._dnp_view:
            return
        self._dnp_view = False
        self._btn_dnp_view.blockSignals(True)
        self._btn_dnp_view.setChecked(False)
        self._btn_dnp_view.blockSignals(False)

    def _on_dnp_view_toggled(self, checked: bool) -> None:
        if self._model is None:
            return
        self._dnp_view = checked
        if checked:
            # Whole-board DNP set drives the view — drop any single-row selection.
            self._forget_found()
            self._current_index = -1
            self._bom_table.blockSignals(True)
            self._bom_table.clearSelection()
            self._bom_table.setCurrentCell(-1, -1)  # else re-clicking the same cell emits nothing
            self._bom_table.blockSignals(False)
            self._update_navigation()
            n = len(self._dnp)
            self.statusBar().showMessage(
                f"DNP view: {n} part(s) marked Do Not Fit"
                if n else
                "DNP view: no parts marked Do Not Fit — load a .PrjPcb for DNP data"
            )
        self._update_viewer()
        self._auto_zoom_if_enabled()
        self._show_search_status()

    def _on_viewer_double_click(self, side: str, item_x: float, item_y: float) -> None:
        """Toggle the part under a double-click in the viewer of a side."""
        if self._model is None:
            return
        hidden = self._model.hidden_designators_for_side(side)
        active = self._active_designators()
        if active is not None and not self._search_drives_view():
            # A row or the DNP view is active: only its refs, on this side
            allowed: set[str] | None = set(active) - hidden
            exclude = None
        else:
            allowed = None
            exclude = hidden
        vx, vy = self._model.viewbox_origin
        desig = self._model.component_at_svg(item_x + vx, item_y + vy, exclude=exclude, allowed=allowed)
        if desig is None:
            return
        if desig not in self._row_of and desig not in self._placement.placed:
            self.statusBar().showMessage(f"{desig} is not in the BOM, so it cannot be placed")
            return
        self._placement.toggle(desig)
        self._record_step(_PlacementStep((desig,)))
        self._update_viewer()
        self._update_bom_row_for(desig)
        self._auto_save_if_enabled()

    def _on_save_state(self) -> None:
        self._save_state_interactive()

    def _save_state_interactive(self) -> bool:
        """Save via file dialog. Returns True if saved."""
        default = ""
        if self._model and self._model.filepath:
            default = str(self._model.filepath.with_suffix(".popstate.json"))
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Population State", default,
            "Population State (*.json);;All Files (*)",
        )
        if not path:
            return False
        try:
            self._placement.save(Path(path))
        except OSError as exc:
            self._show_error("Save State Error", f"Failed to save progress:\n{exc}")
            return False
        self._lbl_auto_save_error.clear()
        self.statusBar().showMessage(f"Saved: {Path(path).name}")
        return True

    def _on_open_state(self) -> None:
        if not self._confirm_discard_unsaved():
            return
        default_dir = ""
        if self._model and self._model.filepath:
            default_dir = str(self._model.filepath.parent)
        path, _ = QFileDialog.getOpenFileName(
            self, "Open Population State", default_dir,
            "Population State (*.json);;All Files (*)",
        )
        if path:
            self._load_state(Path(path))

    def _load_state(self, path: Path) -> None:
        """Replace the progress by that of a file. The caller asks about unsaved changes."""
        model = self._model
        try:
            loaded = PopulationState()  # ask about it before giving up what is shown
            loaded.load(path)
            check = loaded.attach(model.board_name, model.file_hash, model.designators,
                                  list(self._variants), self._combo_variant.currentText())
            if check.board_changed and QMessageBox.question(
                self, "Open State",
                "\n\n".join(check.warnings) + "\n\nUse it for this board anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            ) != QMessageBox.StandardButton.Yes:
                return
            self._placement.load(path)
        except (OSError, ValueError) as exc:
            self._show_error("Open State Error", f"Failed to load {path.name}:\n{exc}")
            return
        if check.board_changed:
            self._placement.set_board(model.board_name, model.file_hash)
        self._lbl_auto_save_error.clear()
        self._show_banner(self._attach_placement().warnings)
        self._show_variant()
        self._show_other_placement()
        self.statusBar().showMessage(f"Loaded: {path.name}")

    def _confirm_discard_unsaved(self) -> bool:
        """Prompt when placement progress is unsaved. Returns True to proceed."""
        # Don't trust the Auto Save button: a successful save clears is_modified,
        # so it is still set if auto-save failed or the board has no file path.
        if not self._placement.is_modified:
            return True
        resp = QMessageBox.question(
            self,
            "Unsaved Progress",
            "Placement progress has unsaved changes. Save before continuing?",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if resp == QMessageBox.StandardButton.Cancel:
            return False
        if resp == QMessageBox.StandardButton.Save:
            return self._save_state_interactive()
        return True

    def _on_auto_save_toggled(self, checked: bool) -> None:
        self._settings.setValue("autoSave", checked)
        self._auto_save_if_enabled()

    def _auto_save_if_enabled(self) -> None:
        self._lbl_auto_save_error.clear()
        if (
            self._btn_auto_save.isChecked()
            and self._model is not None
            and self._model.filepath is not None
        ):
            try:
                self._placement.save(self._model.filepath.with_suffix(".popstate.json"))
            except OSError as exc:
                self._lbl_auto_save_error.setText("Auto-save failed: progress not saved")
                self._lbl_auto_save_error.setToolTip(str(exc))

    # ------------------------------------------------------------------
    # Exports
    # ------------------------------------------------------------------

    def _on_export(self, kind: str) -> None:
        """Save the BOM ("csv"), the progress ("report") or the assembly sheets ("sheets")."""
        model = self._model
        if model is None:
            return
        self._flush_search()
        bom = [entry for entry, _visible in self._active_bom]
        export = Export.of(model, self._combo_variant.currentText(), bom, self._dnp, self._placement)
        shown = None
        if self._act_only_shown.isChecked():
            shown = {row for row in range(len(bom)) if not self._bom_table.isRowHidden(row)}
        rows = export.rows(shown, self._act_skip_complete.isChecked())
        if not rows and kind != "report":
            self.statusBar().showMessage("Nothing to export: no BOM rows are left by the Export options")
            return
        title, name, file_filter = {
            "csv": ("Export BOM", "BOM.csv", "CSV Files (*.csv)"),
            "report": ("Export Progress Report", "progress.html", "HTML Files (*.html)"),
            "sheets": ("Export Assembly Sheets", "assembly.pdf", "PDF Files (*.pdf)"),
        }[kind]
        text, _ = QFileDialog.getSaveFileName(
            self, title, str(model.filepath.parent / export.file_name(name)) if model.filepath
            else export.file_name(name), f"{file_filter};;All Files (*)",
        )
        if not text:
            return
        path = Path(text)
        try:
            if kind == "csv":
                path.write_bytes(bom_csv(export, rows))
            elif kind == "report":
                path.write_text(report_html(export), encoding="utf-8")
            elif not save_pdf(self, export, rows, self._paper_group.checkedAction().text(), path):
                self.statusBar().showMessage("Export cancelled")
                return
        except Exception as exc:
            self._show_error("Export Error", f"Failed to export {path.name}:\n{exc}")
            return
        self.statusBar().showMessage(f"Exported: {path.name}")

    # ------------------------------------------------------------------
    # Recent files
    # ------------------------------------------------------------------

    _MAX_RECENT = 8

    def _recent_files(self) -> list[str]:
        val = self._settings.value("recentFiles", [])
        if isinstance(val, str):  # QSettings can collapse a 1-item list to str
            val = [val]
        return [p for p in (val or []) if p]

    def _add_recent_file(self, path: Path | None) -> None:
        if path is None:
            return
        paths = self._recent_files()
        s = str(path)
        if s in paths:
            paths.remove(s)
        paths.insert(0, s)
        self._settings.setValue("recentFiles", paths[: self._MAX_RECENT])
        self._rebuild_recent_menu()

    def _rebuild_recent_menu(self) -> None:
        self._recent_menu.clear()
        paths = self._recent_files()
        if not paths:
            act = QAction("(No recent files)", self)
            act.setEnabled(False)
            self._recent_menu.addAction(act)
        for p in paths:
            act = QAction(Path(p).name, self)
            act.setToolTip(p)
            act.triggered.connect(lambda checked=False, pp=p: self._open_recent(pp))
            self._recent_menu.addAction(act)
        self._recent_menu.addSeparator()
        act = self._recent_menu.addAction("Reopen Last Board on Startup")
        act.setCheckable(True)
        act.setChecked(read_bool(self._settings, "reopenLast", False))
        act.toggled.connect(lambda checked: self._settings.setValue("reopenLast", checked))
        act = self._recent_menu.addAction("Reset Layout")
        act.setToolTip("Go back to the default window size, splitter position and column widths")
        act.triggered.connect(lambda: self._layout.reset())

    def _open_recent(self, path_str: str) -> None:
        p = Path(path_str)
        if not p.exists():
            self._show_error("File Not Found", f"File no longer exists:\n{p}")
            return
        self._load_file(p)

    # ------------------------------------------------------------------
    # Undo / redo of placement changes
    # ------------------------------------------------------------------

    def _record_step(self, change: _PlacementStep) -> None:
        self._undo.append(change)
        del self._undo[:-200]
        self._redo.clear()

    def _undo_toggle(self) -> None:
        self._pop_toggle(self._undo, self._redo, "Undo")

    def _redo_toggle(self) -> None:
        self._pop_toggle(self._redo, self._undo, "Redo")

    def _pop_toggle(self, source: list[_PlacementStep], dest: list[_PlacementStep],
                    verb: str) -> None:
        if not source or self._model is None:
            return
        change = source.pop()
        dest.append(change)
        if change.whole_row:
            placed = source is self._redo
            row = self._row_of[change.designators[0]]
            note = self._set_row_placed(row, change.designators, placed)
            what = _parts_text(change.designators, self._active_bom[row][0].comment)
            self.statusBar().showMessage(
                f"{verb}: {what} now {'placed' if placed else 'unplaced'}{note}"
            )
            return
        desig = change.designators[0]  # a toggle is its own inverse
        now_placed = self._placement.toggle(desig)
        self._update_viewer()
        self._update_bom_row_for(desig)
        self._auto_save_if_enabled()
        self.statusBar().showMessage(
            f"{verb}: {desig} is now {'placed' if now_placed else 'unplaced'}"
        )

    # ------------------------------------------------------------------
    # Progress, zoom-to-selection, identify
    # ------------------------------------------------------------------

    def _update_progress(self) -> None:
        if self._model is None:
            self._lbl_progress.setText("")
            return
        parts = [d for _entry, visible in self._active_bom for d in visible]
        units = self._placement.progress(parts, self._dnp)
        self._update_unit_controls(units, len(parts))
        index = self._combo_unit.currentIndex()
        pct = (100.0 * units[index].done / len(parts)) if parts else 0.0
        text = f"Fitted {units[index].done}/{len(parts)} ({pct:.1f}%)"
        if len(units) > 1:
            batch = 100 * sum(u.done for u in units) // (len(parts) * len(units) or 1)
            text += f"  |  Unit {index + 1} of {len(units)} — batch {batch}%"
        if units[index].issues:
            text += f"  |  {count_text(units[index].issues)}"
        lines = sum(bool(line and line.flag) for line, _parts in self._row_notes)
        if lines:
            text += f"  |  {count_text(lines, 'flagged BOM line')}"
        self._lbl_progress.setText(text)

    def _active_designators(self) -> list[str] | None:
        """Designators currently highlighted on the board: every DNP part when the DNP
        view is on, else the selected BOM row's components, else the part that was found,
        else the search matches (or None)."""
        if self._model is None:
            return None
        if self._found is not None:
            return [self._found]
        if self._dnp_view:
            if not self._dnp:
                return None
            return [d for _entry, visible in self._active_bom for d in visible if d in self._dnp]
        if 0 <= self._current_index < len(self._active_bom):
            return self._active_bom[self._current_index][1]
        return self._search_hits

    def _search_drives_view(self) -> bool:
        """Whether the board shows the search matches, or the part that was found: a selected
        row or the DNP view wins."""
        return self._current_index < 0 and not self._dnp_view

    def _highlighted_on(self, side: str, active: list[str] | None) -> frozenset[str]:
        """The parts to highlight in the viewer of a side. active: _active_designators()

        Parts that are not in the BOM are drawn on both sides. Both Sides highlights one that
        was found only on the side it is on."""
        if self._found is not None and self._view_side == BOTH \
                and self._model.designator_side(self._found) not in (side, None):
            return frozenset()
        return frozenset(active or ()) - self._model.hidden_designators_for_side(side)

    def _selection_bounds(self, side: str) -> tuple[float, float, float, float] | None:
        """Union bbox (SVG coords) of the active components on a side."""
        active = self._active_designators()
        if self._model is None or active is None:
            return None
        boxes = [
            self._model.component_bounds[d]
            for d in self._highlighted_on(side, active)
            if d in self._model.component_bounds
        ]
        if not boxes:
            return None
        return (
            min(b[0] for b in boxes),
            min(b[1] for b in boxes),
            max(b[2] for b in boxes),
            max(b[3] for b in boxes),
        )

    def _zoom_to_selection(self) -> None:
        """Zoom to the active components on each viewed side. If only one side has any, the
        view of the other shows the whole board."""
        bounds = {side: self._selection_bounds(side) for side in self._shown_viewers()}
        if not any(bounds.values()):
            return
        vx, vy = self._model.viewbox_origin
        for side, box in bounds.items():
            if box is None:
                self._viewers[side].fit_to_view()
                continue
            x0, y0, x1, y1 = box
            size = max(x1 - x0, y1 - y0)
            pad = size * 0.15 + 1.0
            if self._found is not None:  # with its neighbours, to recognise the place by
                pad = min(size / 2 + 5.0, max(self._model.viewbox[2:]) / 4)
            self._viewers[side].zoom_to_item_rect(QRectF(
                x0 - vx - pad, y0 - vy - pad,
                (x1 - x0) + 2 * pad, (y1 - y0) + 2 * pad,
            ))

    def _on_auto_zoom_toggled(self, checked: bool) -> None:
        if checked:
            self._zoom_to_selection()

    def _auto_zoom_if_enabled(self) -> None:
        if self._btn_auto_zoom.isChecked():
            if self._active_designators() is not None:
                self._zoom_to_selection()
            else:
                self._fit_view()

    def _row_index_of(self, desig: str) -> int | None:
        return self._row_of.get(desig)

    def _on_viewer_click(self, side: str, item_x: float, item_y: float) -> None:
        """Single click in the viewer of a side: identify the component in the status bar,
        the BOM and a details card."""
        if self._model is None:
            return
        hidden = self._model.hidden_designators_for_side(side)
        vx, vy = self._model.viewbox_origin
        desig = self._model.component_at_svg(item_x + vx, item_y + vy, exclude=set(hidden))
        if desig is None:
            return
        row = self._row_index_of(desig)
        parts = [desig]
        if row is not None:
            entry = self._active_bom[row][0]
            parts.append(entry.comment)
            if entry.description:
                parts.append(entry.description)
        msg = " — ".join(parts)
        if row is not None:
            msg += f"  (row {row + 1})"
            self._flash_bom_row(row)
        self.statusBar().showMessage(msg, 6000)
        viewer = self._viewers[side]
        self._details.move_to(viewer)
        self._details.show_part(self._part_details(desig), viewer.item_to_view(item_x, item_y))

    def _part_details(self, desig: str) -> PartDetails:
        placed, dnp = desig in self._placement.placed, desig in self._dnp
        if placed:
            status, color = "Placed" + (" (marked DNP)" if dnp else ""), _PLACED_TEXT_COLOR
        elif dnp:
            status, color = "DNP — do not fit", _DNP_TEXT_COLOR
        else:
            status, color = "Not placed", "#ddd"
        row = self._row_index_of(desig)
        side = {"TOP": "Top", "BOTTOM": "Bottom", None: ""}[self._model.designator_side(desig)]
        if row is None:
            values = ("", "", "", "", "", side, status, "Not in the BOM")
            part_number, links = "", []
            line = None
        else:
            entry, visible = self._active_bom[row]
            part_number, links = entry.part_number, entry.distributor_links()
            footprint, variant = entry.footprint, ""
            substitute = entry.substitutes.get(desig)
            if substitute is not None:
                variant = substitute.details
                if substitute.footprint_note:
                    footprint += f" ({substitute.footprint_note})"
            values = (
                entry.comment, part_number, entry.description, footprint, variant,
                side, status,
                f"{row + 1} (quantity {len(visible)})",
            )
            line = self._placement.line_notes.get(entry.key)
        note = self._placement.part_notes.get(desig)
        values += (note.summary if note else "", line.summary if line else "")
        fields = list(zip(DetailsCard.CAPTIONS, values))
        return PartDetails(desig, part_number, fields, color, links)

    def _on_copy_detail(self, text: str) -> None:
        QApplication.clipboard().setText(text)
        self.statusBar().showMessage(f"Copied {text}", 6000)

    # ------------------------------------------------------------------
    # Notes. They are not part of undo and redo, which are for placement.
    # ------------------------------------------------------------------

    def _on_edit_part_note(self, desig: str) -> None:
        row = self._row_of.get(desig)
        name = f"{desig} — {self._active_bom[row][0].comment}" if row is not None else desig
        self._edit_note(
            f"Note on {desig}, {self._placement.active_label}", name,
            self._placement.part_notes.get(desig, Note()),
            lambda flag, text: self._placement.set_part_note(desig, flag, text), desig,
        )

    def _on_edit_line_note(self, row: int) -> None:
        entry, visible = self._active_bom[row]
        self._edit_note(
            "Note on BOM Line, All Units", _parts_text(visible, entry.comment),
            self._row_notes[row][0] or Note(),
            lambda flag, text: self._placement.set_line_note(entry.key, flag, text),
            f"BOM line {row + 1}",
        )

    def _edit_note(self, title: str, subject: str, note: Note,
                   change: Callable[[str, str], None], what: str) -> None:
        """Let the user edit a note, and save it with `change`."""
        editor = NoteEditor(self, title, subject, note)
        accepted = editor.exec() == NoteEditor.DialogCode.Accepted
        editor.deleteLater()
        if not accepted:
            return
        try:
            change(editor.flag, editor.text)
        except ValueError as exc:
            self._show_error("Note Error", f"Not saved: {exc}.")
            return
        self._bom_table.blockSignals(True)
        for row in range(len(self._active_bom)):
            self._refresh_row_notes(row)
        self._bom_table.blockSignals(False)
        self._apply_row_filters()
        self._update_viewer()
        self._update_progress()
        self._auto_save_if_enabled()
        saved = editor.flag or editor.text.strip()
        self.statusBar().showMessage(f"{'Noted on' if saved else 'No note on'} {what}")

    def _refresh_row_notes(self, row: int) -> None:
        """Bring the marker, tooltip and search data of a row in line with its notes."""
        entry, visible = self._active_bom[row]
        line = self._placement.line_notes.get(entry.key)
        parts = part_notes_of(visible, self._placement.part_notes)
        if self._row_notes[row] == (line, parts):
            return
        self._row_notes[row] = (line, parts)
        found = [note for note in (line, *(note for _d, note in parts)) if note]
        self._search_texts[row] = _entry_search_texts(entry, found)
        text = "\n".join(filter(None, (entry.description, entry.variant_note,
                                       row_tooltip(line, parts))))
        name_item, pn_item = self._bom_table.item(row, 4), self._bom_table.item(row, 5)
        for item in (name_item, pn_item):
            item.setToolTip(rich_tooltip(text) if found else text)
        name_item.setData(
            Qt.ItemDataRole.DecorationRole,
            _row_pixmap(entry.variant_badge, worst_flag(found), self.devicePixelRatioF()),
        )

    def _flash_bom_row(self, row: int) -> None:
        """Scroll to a BOM row and briefly highlight it without changing the selection."""
        item = self._bom_table.item(row, 0)
        if item is None:
            return
        self._bom_table.scrollToItem(item)
        brush = QBrush(QColor(255, 200, 0, 130))
        self._bom_table.blockSignals(True)
        for col in range(8):
            it = self._bom_table.item(row, col)
            if it:
                it.setBackground(brush)
        self._bom_table.blockSignals(False)
        QTimer.singleShot(800, lambda: self._unflash_bom_row(row))

    def _unflash_bom_row(self, row: int) -> None:
        if 0 <= row < len(self._active_bom):
            self._bom_table.blockSignals(True)
            self._refresh_bom_row(row)
            self._bom_table.blockSignals(False)

    # ------------------------------------------------------------------
    # State management
    # ------------------------------------------------------------------

    def _rebuild_active_bom(self, keep_view: bool = False) -> None:
        """Show the BOM of the active variant in the chosen order.

        keep_view: the board is the same, so keep the column widths, and the selection if
        that part type is still in the BOM."""
        if self._model is None:
            self._bom = []
            self._active_bom = []
            self._row_of = {}
            self._search_texts = []
            self._row_notes = []
            self._populate_bom_table([])
            return

        selected = None
        if keep_view and self._current_index >= 0:
            selected = self._active_bom[self._current_index][0].key
        self._bom, self._variant_note = self._model.apply_variant(self._variant)
        result: list[tuple[BomEntry, list[str]]] = [
            (entry, entry.designators)
            for entry in ordered(self._bom, self._combo_order.currentData(),
                                 lambda e: len(self._to_place(e)))
        ]
        self._active_bom = result
        self._row_of = {}
        for row, (_entry, visible) in enumerate(result):
            for d in visible:
                self._row_of.setdefault(d, row)  # first row wins
        self._search_texts = [_entry_search_texts(entry) for entry, _visible in result]
        self._row_notes = [(None, []) for _ in result]
        self._current_index = -1
        if selected is not None:
            self._current_index = next(
                (row for row, (entry, _) in enumerate(result) if entry.key == selected), -1)
        self._bom_table.blockSignals(True)
        self._bom_table.clearSelection()
        self._bom_table.setCurrentCell(-1, -1)  # else re-clicking the same cell emits nothing
        self._bom_table.blockSignals(False)
        self._populate_bom_table(result, keep_columns=keep_view)
        if self._current_index >= 0:
            self._bom_table.blockSignals(True)
            self._bom_table.selectRow(self._current_index)
            self._bom_table.scrollToItem(self._bom_table.item(self._current_index, 0))
            self._bom_table.blockSignals(False)
        self._update_navigation()

    # Table columns whose header orders the BOM when clicked
    _COLUMN_ORDERS = {0: DEFAULT_ORDER, 1: "quantity", 3: REMAINING, 4: "name", 5: "part_number"}

    def _on_header_clicked(self, column: int) -> None:
        index = self._combo_order.findData(self._COLUMN_ORDERS.get(column))
        if index == self._combo_order.currentIndex():
            self._reorder()
        elif index >= 0:
            self._combo_order.setCurrentIndex(index)

    def _on_order_changed(self) -> None:
        order = self._combo_order.currentData()
        self._settings.setValue("bomOrder", order)
        self._btn_resort.setEnabled(order == REMAINING)
        self._reorder()

    def _reorder(self) -> None:
        """Sort the BOM by the chosen order. Placing parts does not do this, so that rows
        never move by themselves under the Remaining order."""
        if self._model is None:
            return
        self._flush_search()
        self._rebuild_active_bom(keep_view=True)
        if self._current_index < 0:
            self._bom_table.scrollToTop()
        self._update_viewer()  # the details card shows the row number
        self.setFocus()  # else ↑ and ↓, which step the BOM, would pick another order in the box
        self.statusBar().showMessage(f"Order: {self._combo_order.currentText()}")

    def _select_row(self, index: int) -> None:
        self._exit_dnp_view()
        self._forget_found()
        self._current_index = index
        self._bom_table.blockSignals(True)
        self._bom_table.selectRow(index)
        self._bom_table.scrollToItem(self._bom_table.item(index, 0))
        self._bom_table.blockSignals(False)
        self._update_navigation()
        self._update_viewer()
        self._auto_zoom_if_enabled()
        self._show_search_status()

    def _update_viewer(self) -> None:
        """Bring the board in line with the selection, the placement and the view options."""
        if self._model is None:
            return
        active = self._active_designators()
        for side, viewer in self._shown_viewers().items():
            self._update_side(side, viewer, active)
        if self._details.part is not None:  # its placed/DNP status may have changed
            self._details.show_part(self._part_details(self._details.part.designator))

    def _update_side(self, side: str, viewer: PcbViewer, active: list[str] | None) -> None:
        """Update the viewer of one side. active: _active_designators()"""
        model = self._model
        hide = model.hidden_designators_for_side(side)
        shown = self._highlighted_on(side, active)
        labels = shown if self._btn_labels.isChecked() else frozenset()
        color = SELECT_HIGHLIGHT_COLOR
        if self._search_drives_view():
            color = SEARCH_HIGHLIGHT_COLOR
            if len(shown) > SEARCH_LABEL_LIMIT:
                labels = frozenset()
        show_silk = self._btn_silkscreen.isChecked()
        # Parts are only drawn at full strength when nothing is selected or hidden
        dimmed = bool(active or hide)
        viewer.set_board(
            (side, show_silk, dimmed),
            lambda: model.board_layer_svg(hide, show_silk, dimmed),
        )
        viewer.set_selection(
            (side, show_silk, shown, color),
            lambda: model.selection_layer(shown, hide, show_silk, color),
        )
        viewer.set_markers(model.marker_layer_svg(
            shown & self._placement.placed,
            shown & self._dnp,
            labels,
            mirrored=(side == "BOTTOM"),
            notes={d: note.flag for d, note in self._placement.part_notes.items()
                   if d not in hide} if self._btn_notes.isChecked() else {},
        ))

    def _update_navigation(self) -> None:
        if self._model is None:
            self._btn_prev.setEnabled(False)
            self._btn_next.setEnabled(False)
            self._btn_place_row.setEnabled(False)
            self._lbl_step.setText("")
            return
        n = len(self._active_bom)
        idx = self._current_index
        self._btn_prev.setEnabled(self._visible_row_from(-1) is not None)
        self._btn_next.setEnabled(self._visible_row_from(1) is not None)
        self._btn_place_row.setEnabled(idx >= 0)  # the DNP view has no current row
        self._lbl_step.setText(f"Step {idx + 1} of {n}" if idx >= 0 else f"0 of {n}")

    def _resize_rows(self) -> None:
        """Fit every visible row to its contents."""
        self._row_height_timer.stop()
        self._bom_table.resizeRowsToContents()  # skips hidden rows
        self._stale_rows = {
            row for row in range(self._bom_table.rowCount()) if self._bom_table.isRowHidden(row)
        }

    def _populate_bom_table(self, active: list[tuple[BomEntry, list[str]]],
                            keep_columns: bool = False) -> None:
        placed = self._placement.placed
        dnp = self._dnp
        effective = placed | dnp
        self._bom_table.blockSignals(True)
        self._bom_table.clearContents()
        self._bom_table.setRowCount(len(active))
        for row, (entry, visible) in enumerate(active):
            placed_count = sum(1 for d in visible if d in effective)
            def _centered(text: str) -> QTableWidgetItem:
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                return item
            self._bom_table.setItem(row, 0, _centered(str(row + 1)))
            self._bom_table.setItem(row, 1, _centered(str(len(visible))))
            self._bom_table.setItem(row, 2, _centered(str(placed_count)))
            self._bom_table.setItem(row, 3, _centered(str(len(visible) - placed_count)))
            tooltip = "\n".join(filter(None, (entry.description, entry.variant_note)))
            name_item = QTableWidgetItem(entry.comment)
            name_item.setToolTip(tooltip)
            pn_item = QTableWidgetItem(entry.part_number)
            pn_item.setToolTip(tooltip)
            if entry.variant_badge:
                name_item.setData(
                    Qt.ItemDataRole.DecorationRole,
                    _badge_pixmap(entry.variant_badge, self.devicePixelRatioF()),
                )
                for item in (name_item, pn_item):
                    font = item.font()
                    font.setItalic(True)
                    item.setFont(font)
            self._bom_table.setItem(row, 4, name_item)
            self._bom_table.setItem(row, 5, pn_item)
            self._bom_table.setItem(row, 6, QTableWidgetItem(_refs_html(entry.top_refs, placed, dnp)))
            self._bom_table.setItem(row, 7, QTableWidgetItem(_refs_html(entry.bot_refs, placed, dnp)))
            _apply_row_colors(self._bom_table, row, entry.top_refs, entry.bot_refs, visible, placed, dnp)
            self._refresh_row_notes(row)
        self._bom_table.blockSignals(False)
        if not keep_columns:
            self._layout.apply_columns()
        self._stale_rows.clear()  # everything is measured below
        self._apply_row_filters()
        self._resize_rows()

    def _refresh_bom_row(self, row: int) -> None:
        """Refresh counts, ref HTML, colours and notes of one BOM row in place."""
        entry, visible = self._active_bom[row]
        placed = self._placement.placed
        dnp = self._dnp
        effective = placed | dnp
        placed_count = sum(1 for d in visible if d in effective)
        placed_item = self._bom_table.item(row, 2)
        to_place_item = self._bom_table.item(row, 3)
        if placed_item:
            placed_item.setText(str(placed_count))
        if to_place_item:
            to_place_item.setText(str(len(visible) - placed_count))
        top_item = self._bom_table.item(row, 6)
        bot_item = self._bom_table.item(row, 7)
        if top_item:
            top_item.setText(_refs_html(entry.top_refs, placed, dnp))
        if bot_item:
            bot_item.setText(_refs_html(entry.bot_refs, placed, dnp))
        _apply_row_colors(self._bom_table, row, entry.top_refs, entry.bot_refs, visible, placed, dnp)
        self._refresh_row_notes(row)

    def _update_bom_colors(self) -> None:
        """Refresh ref HTML and row/cell colours without rebuilding the whole table."""
        self._bom_table.blockSignals(True)
        for row in range(len(self._active_bom)):
            self._refresh_bom_row(row)
        self._bom_table.blockSignals(False)
        self._stale_rows.clear()  # everything is measured below
        self._apply_row_filters()
        self._resize_rows()
        self._bom_table.viewport().update()
        self._update_progress()

    def _update_bom_row_for(self, desig: str) -> None:
        """Refresh only the BOM row containing the given designator (toggle hot path)."""
        row = self._row_index_of(desig)
        if row is not None:
            self._update_bom_row(row)

    def _update_bom_row(self, row: int) -> None:
        """Refresh one BOM row, and what depends on it, after a placement change."""
        self._bom_table.blockSignals(True)
        self._refresh_bom_row(row)
        self._bom_table.blockSignals(False)
        self._bom_table.resizeRowToContents(row)  # also right for a hidden row
        self._update_progress()
        if self._btn_hide_fitted.isChecked() or self._search_box.text().strip():
            self._apply_row_filters()

    def _on_filters_changed(self, *_args) -> None:
        """The user changed the search, Hide Fitted or Issues Only."""
        before = self._search_hits
        self._apply_row_filters()
        if (self._search_drives_view() and self._found is None
                and self._search_hits != before):
            self._auto_zoom_if_enabled()
        if self._search_box.text().strip():
            self._show_search_status()
        elif self.statusBar().currentMessage().startswith("Search:"):
            self.statusBar().showMessage("Search cleared")

    def _show_search_status(self) -> None:
        """Say what an active search highlights on the board, or drop that message
        once something else is highlighted. A found part has a message of its own."""
        if self._found is not None:
            return
        if (self._model is None or not self._search_drives_view()
                or not self._search_box.text().strip()):
            if self.statusBar().currentMessage().startswith("Search:"):
                self.statusBar().clearMessage()
            return
        hits = self._search_hits
        if hits is None:
            self.statusBar().showMessage("Search: no matching rows")
            return
        hidden = self._model.hidden_designators_for_side(self._view_side)
        rows, on_side = self._search_row_count, sum(d not in hidden for d in hits)
        where = f"{on_side} on this side"
        if self._view_side == BOTH:
            below = self._model.hidden_designators_for_side("TOP")
            on_bottom = sum(d in below for d in hits)
            where = f"{len(hits) - on_bottom} on the top, {on_bottom} on the bottom"
        self.statusBar().showMessage(
            f"Search: {rows} row{'s' * (rows != 1)}, {len(hits)} part{'s' * (len(hits) != 1)}"
            f" ({where})"
        )

    def _apply_row_filters(self) -> None:
        """Hide BOM rows per the Hide Fitted and Issues Only toggles and the search box, and highlight
        the parts of the rows a search leaves."""
        self._filter_timer.stop()
        hide_fitted = self._btn_hide_fitted.isChecked()
        issues_only = self._btn_issues_only.isChecked()
        effective = self._placement.placed | self._dnp
        terms = _query_terms(self._search_box.text())
        search_sn = self._btn_search_sn.isChecked()
        search_refs = self._btn_search_refs.isChecked()
        matched: list[list[str]] = []
        for row, (_entry, visible) in enumerate(self._active_bom):
            hidden = (
                (hide_fitted and bool(visible) and effective.issuperset(visible))
                or (issues_only and not any(self._row_notes[row]))
                or not _entry_matches(self._search_texts[row], terms,
                                      search_sn=search_sn, search_refs=search_refs)
            )
            self._bom_table.setRowHidden(row, hidden)
            if not hidden and row in self._stale_rows:
                self._stale_rows.discard(row)
                self._bom_table.resizeRowToContents(row)
            if terms and not hidden:
                matched.append(visible)
        self._update_navigation()
        self._search_row_count = len(matched)
        hits = [d for visible in matched for d in visible] or None
        if hits != self._search_hits:
            self._search_hits = hits
            if self._search_drives_view():
                self._update_viewer()

    # ------------------------------------------------------------------
    # Finding one part
    # ------------------------------------------------------------------

    def _on_search_entered(self) -> None:
        """Enter in the filter box: find the part, if the text is the designator of one."""
        if self._model is None:
            return
        desig = self._model.find_designator(self._search_box.text())
        if desig is not None:
            self._find_part(desig)

    def _find_part(self, desig: str) -> None:
        """Highlight one part, wherever it is, and zoom to it."""
        model = self._model
        self._deselect_row()
        self._found = desig
        self._flush_search()  # the table shows what matches the text, as without Enter
        side = model.designator_side(desig)
        if side is None or self._view_side in (side, BOTH):
            self._update_viewer()
        else:
            (self._btn_top_view if side == "TOP" else self._btn_bottom_view).setChecked(True)
            self._set_view_side(side)
        QTimer.singleShot(0, lambda: self._show_found(desig))  # once the panes have their size

        row = self._row_index_of(desig)
        parts = [desig]
        if side is not None:
            parts.append(f"{side.lower()} side")
        parts.append("not in the BOM" if row is None else self._active_bom[row][0].comment)
        if desig in self._dnp:
            parts.append("DNP, not fitted")
        count = len(model.instance_bounds(desig))
        if count != 1:
            parts.append(f"{count} parts have this designator" if count else "nothing to see on the board")
        self._found_message = " — ".join(parts)
        self.statusBar().showMessage(self._found_message)
        if row is not None:
            self._flash_bom_row(row)
        self._search_box.selectAll()  # so that the next one can be typed right away

    def _show_found(self, desig: str) -> None:
        """Zoom to the part just found, and open the details card on it."""
        if self._found != desig:
            return
        self._zoom_to_selection()
        shown = self._shown_viewers()
        side = self._model.designator_side(desig)
        viewer = shown.get(side) or next(iter(shown.values()))
        at = None
        if desig in self._model.component_bounds:
            x0, y0, x1, y1 = self._model.component_bounds[desig]
            vx, vy = self._model.viewbox_origin
            at = viewer.item_to_view((x0 + x1) / 2 - vx, (y0 + y1) / 2 - vy)
        self._details.move_to(viewer)
        self._details.show_part(self._part_details(desig), at)

    def _forget_found(self) -> None:
        """Have no found part, nor its message. The caller updates the viewer."""
        if self._found is None:
            return
        self._found = None
        if self.statusBar().currentMessage() == self._found_message:
            self.statusBar().clearMessage()

    def _leave_found(self) -> None:
        """Go back from the found part, if there is one, to what matches the filter box."""
        if self._found is None:
            return
        self._forget_found()
        self._update_viewer()
        self._auto_zoom_if_enabled()
        self._show_search_status()

    def _on_search_edited(self) -> None:
        if self._found is None:
            self._filter_timer.start()
            return
        # No debounce: the old matches would light up until the new ones do
        self._forget_found()
        self._apply_row_filters()
        self._update_viewer()
        self._auto_zoom_if_enabled()
        self._show_search_status()

    def _on_escape(self) -> None:
        """Close the details card. If there is none, leave the found part."""
        if self._details.part is not None:
            self._details.close_card()
        else:
            self._leave_found()

    # ------------------------------------------------------------------
    # Keyboard navigation
    # ------------------------------------------------------------------

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Down and not self._bom_table.hasFocus():
            self._on_next()
        elif event.key() == Qt.Key.Key_Up and not self._bom_table.hasFocus():
            self._on_prev()
        elif (event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.isAutoRepeat()
                and isinstance(self.focusWidget(), QAbstractButton)):
            self.focusWidget().click()  # Space, the usual key for this, places the row
        else:
            super().keyPressEvent(event)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._row_height_timer.start()

    def closeEvent(self, event) -> None:
        if self._worker is not None and self._placement.is_modified:
            # The save prompt runs an event loop, so the load could finish behind it
            # and replace the very progress it is asking about.
            self.statusBar().showMessage(
                "Unsaved progress and a board still loading — close again once it has loaded."
            )
            event.ignore()
            return
        if not self._confirm_discard_unsaved():
            event.ignore()
            return
        self._layout.save()
        self._closing = True
        if self._worker is not None:
            # The parse can't be interrupted, and destroying a running QThread
            # crashes: disappear now, then let it finish before the app exits.
            if self._progress_dlg is not None:
                self._progress_dlg.close()
                self._progress_dlg = None
            self.hide()
            self._worker.wait()
        event.accept()

    # ------------------------------------------------------------------
    # Context menus
    # ------------------------------------------------------------------

    def _on_bom_context_menu(self, pos) -> None:
        row = self._bom_table.rowAt(pos.y())
        if row < 0 or row >= len(self._active_bom):
            return
        entry, visible = self._active_bom[row]
        top_refs = entry.top_refs
        bot_refs = entry.bot_refs
        menu = QMenu(self)
        menu.addAction("Edit Line Note…" if self._row_notes[row][0] else "Add Line Note…",
                       lambda: self._on_edit_line_note(row))
        menu.addSeparator()
        a_all = QAction(f"Copy All Refs ({len(visible)})", self)
        a_all.triggered.connect(lambda: QApplication.clipboard().setText(", ".join(visible)))
        menu.addAction(a_all)
        if top_refs:
            a_top = QAction(f"Copy Top Refs ({len(top_refs)})", self)
            a_top.triggered.connect(lambda: QApplication.clipboard().setText(", ".join(top_refs)))
            menu.addAction(a_top)
        if bot_refs:
            a_bot = QAction(f"Copy Bottom Refs ({len(bot_refs)})", self)
            a_bot.triggered.connect(lambda: QApplication.clipboard().setText(", ".join(bot_refs)))
            menu.addAction(a_bot)
        menu.exec(self._bom_table.viewport().mapToGlobal(pos))

    # ------------------------------------------------------------------
    # Error display
    # ------------------------------------------------------------------

    def _show_error(self, title: str, message: str) -> None:
        self.statusBar().showMessage(f"Error: {title}")
        QMessageBox.critical(self, title, message)


def main(pcb_path: Path | None) -> None:
    app = QApplication(sys.argv[:1])  # don't pass argparse args to Qt
    app.setApplicationName("Altium Assembly Tool")
    app.setWindowIcon(QIcon(str(ICON_PATH)))
    window = MainWindow()
    window.show()
    QTimer.singleShot(100, lambda: window.open_at_start(pcb_path))
    sys.exit(app.exec())


if __name__ == "__main__":
    main(_pcb_path)
