"""sheets_pdf.py — The assembly sheets of exports.py as a PDF, for the desktop app."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from PySide6.QtCore import (
    QBuffer, QByteArray, QIODevice, QMarginsF, QRectF, QSizeF, Qt, QThread, QTimer, Signal,
)
from PySide6.QtGui import (
    QColor, QFont, QPageLayout, QPageSize, QPainter, QPdfWriter, QTextDocument, QTextOption,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QProgressDialog, QWidget

from exports import (
    CAPTION_MM, LABEL_MM, SHEET_HEADING_CSS, Export, picture_layout, sheet_heading, sheet_sides,
)

PAGE_SIZES = {"A4": QPageSize.PageSizeId.A4, "Letter": QPageSize.PageSizeId.Letter}
_MARGIN_MM = 12
_DPI = 600  # only for rounding: everything on the pages is vector graphics
_MIN_PICTURES_MM = 90  # with less room than this below the heading, start a new page


def _renderer(svg: str) -> QSvgRenderer:
    return QSvgRenderer(QByteArray(svg.encode("utf-8")))


def make_pdf(export: Export, rows: Sequence[int], page_size: str,
             proceed: Callable[[int], bool]) -> bytes | None:
    """The PDF with a sheet for each of the rows. proceed is called with the number of
    sheets done; if it returns False, stop and return None."""
    model = export.model
    mm = _DPI / 25.4
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QPdfWriter(buffer)
    writer.setTitle(f"Assembly sheets: {model.board_name}")
    writer.setResolution(_DPI)
    writer.setPageSize(QPageSize(PAGE_SIZES[page_size]))
    writer.setPageMargins(QMarginsF(*[_MARGIN_MM] * 4), QPageLayout.Unit.Millimeter)
    width, height = writer.width(), writer.height()
    boards: dict[str, QSvgRenderer] = {}
    vx, vy, vw, vh = model.viewbox

    painter = QPainter(writer)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for n, row in enumerate(rows):
            if not proceed(n):
                return None
            if n:
                writer.newPage()
            doc = QTextDocument()
            doc.documentLayout().setPaintDevice(writer)
            doc.setDocumentMargin(0)
            wrap = QTextOption()
            wrap.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
            doc.setDefaultTextOption(wrap)
            doc.setDefaultFont(QFont("Segoe UI", 10))
            doc.setDefaultStyleSheet(SHEET_HEADING_CSS)
            doc.setHtml(sheet_heading(export, row))
            doc.setPageSize(QSizeF(width, height))
            for page in range(doc.pageCount()):  # more than one if a row has very many parts
                if page:
                    writer.newPage()
                painter.save()
                painter.translate(0, -page * height)
                doc.drawContents(painter, QRectF(0, page * height, width, height))
                painter.restore()
            last = doc.documentLayout().frameBoundingRect(doc.rootFrame())
            y = last.bottom() - (doc.pageCount() - 1) * height
            if height - y < _MIN_PICTURES_MM * mm:
                writer.newPage()
                y = 0.0

            sides = sheet_sides(export.bom[row])
            scale, beside = picture_layout(model, len(sides), width / mm, (height - y) / mm)
            caption_font = QFont("Segoe UI", 8)
            for i, (side, caption, refs) in enumerate(sides):
                rect = QRectF(0, y, vw * scale * mm, vh * scale * mm)
                if beside:
                    rect.moveLeft(i * (width - rect.width()))
                painter.setFont(caption_font)
                painter.setPen(QColor("#555"))
                painter.drawText(QRectF(rect.x(), y, width, (CAPTION_MM - 1) * mm),
                                 Qt.AlignmentFlag.AlignBottom, caption)
                rect.translate(0, CAPTION_MM * mm)
                if side not in boards:
                    boards[side] = _renderer(model.paper_board_svg(side))
                painter.save()
                painter.setClipRect(rect)
                if side == "BOTTOM":  # mirrored, as on the screen
                    painter.translate(2 * rect.center().x(), 0)
                    painter.scale(-1, 1)
                boards[side].render(painter, rect)
                _renderer(model.paper_selection_svg(
                    side, refs, export.placed, export.dnp, LABEL_MM / scale)).render(painter, rect)
                painter.restore()
                if not beside:
                    y = rect.bottom()
    finally:
        painter.end()
    return bytes(buffer.data())


class _Worker(QThread):
    """Makes and saves the PDF; a large board can take longer than the window may freeze."""

    progress = Signal(int)

    def __init__(self, export: Export, rows: Sequence[int], page_size: str, path: Path) -> None:
        super().__init__()
        self._args = (export, rows, page_size)
        self._path = path
        self.saved = False
        self.error: Exception | None = None

    def run(self) -> None:
        def proceed(done: int) -> bool:
            self.progress.emit(done)
            return not self.isInterruptionRequested()

        try:
            pdf = make_pdf(*self._args, proceed)
            if pdf is not None:
                self._path.write_bytes(pdf)
                self.saved = True
        except Exception as exc:
            self.error = exc


def save_pdf(parent: QWidget, export: Export, rows: Sequence[int], page_size: str,
             path: Path) -> bool:
    """Save the sheets behind a progress dialog. Returns False if the user cancelled, in
    which case there is no file. Raises whatever went wrong."""
    worker = _Worker(export, rows, page_size, path)
    dialog = QProgressDialog(f"Drawing {len(rows)} assembly sheets…", "Cancel", 0, len(rows), parent)
    dialog.setWindowTitle("Export Assembly Sheets")
    dialog.setWindowModality(Qt.WindowModality.WindowModal)
    dialog.setAutoClose(False)
    dialog.setAutoReset(False)
    worker.progress.connect(dialog.setValue)
    worker.finished.connect(dialog.accept)
    dialog.canceled.connect(worker.requestInterruption)
    QTimer.singleShot(0, worker.start)
    dialog.exec()
    worker.wait()
    dialog.deleteLater()
    if worker.error is not None:
        raise worker.error
    return worker.saved
