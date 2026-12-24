"""
pcb_viewer.py — QGraphicsView-based SVG display widget with zoom and pan.
"""
from __future__ import annotations

import html
import re
from collections import OrderedDict
from collections.abc import Callable, Hashable
from typing import NamedTuple

from PySide6.QtCore import QByteArray, QEvent, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPixmapCache, QRegion, QTransform
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsItem,
    QGraphicsScene,
    QGraphicsView,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QToolButton,
)

_ZOOM_FACTOR = 1.15
_ZOOM_MIN = 0.02
_ZOOM_MAX = 80.0
_BACKGROUND = "#1e1e1e"

Box = tuple[float, float, float, float]


def _renderer(svg: str) -> QSvgRenderer | None:
    """Parse an SVG layer; None if it is empty or invalid."""
    if not svg:
        return None
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    return renderer if renderer.isValid() else None


class _LayerItem(QGraphicsItem):
    """The board layer, painted from a pixmap cache unless its content or scale changed.

    Not a QGraphicsSvgItem, because that silently skips the cache in any view larger
    than its maximumCacheSize (1024x768 by default) and, when it does cache, cuts off
    parts lying outside the board's viewBox.
    """

    def __init__(self, parent: QGraphicsItem | None = None) -> None:
        super().__init__(parent)
        self.board: QSvgRenderer | None = None
        self.rect = QRectF()  # the SVG's viewBox in item coordinates
        self.setCacheMode(QGraphicsItem.CacheMode.DeviceCoordinateCache)

    def set_rect(self, rect: QRectF) -> None:
        if rect != self.rect:
            self.prepareGeometryChange()
            self.rect = rect

    def boundingRect(self) -> QRectF:  # noqa: N802 (Qt override)
        # Leaves room for off-board parts. Qt only caches the part inside the viewport.
        margin = 4 * max(self.rect.width(), self.rect.height())
        return self.rect.adjusted(-margin, -margin, margin, margin)

    def paint(self, painter, option, widget=None) -> None:
        if self.board is not None:
            self.board.render(painter, self.rect)


class _OverlayItem(_LayerItem):
    """Selection and marker layers. A child of the board item, so it flips with it."""

    def __init__(self, parent: _LayerItem) -> None:
        super().__init__(parent)
        self.selection: QSvgRenderer | None = None
        self.boxes: list[Box] = []  # SVG coordinates the selection layer replaces
        self.markers: QSvgRenderer | None = None

    def paint(self, painter, option, widget=None) -> None:
        bounds = self.rect
        if self.selection is not None:
            # Blank whole device pixels and redraw everything that belongs there. An
            # unaligned (antialiased) edge would leave a visible seam.
            vb = self.selection.viewBoxF()
            to_device = QTransform.fromTranslate(-vb.x(), -vb.y())
            to_device *= QTransform.fromScale(bounds.width() / vb.width(),
                                              bounds.height() / vb.height())
            world = painter.worldTransform()
            to_device *= world
            region = QRegion()
            for x0, y0, x1, y1 in self.boxes:
                rect = to_device.mapRect(QRectF(x0, y0, x1 - x0, y1 - y0))
                region += rect.toAlignedRect().adjusted(-1, -1, 1, 1)
            painter.save()
            painter.setWorldTransform(QTransform())
            painter.setClipRegion(region, Qt.ClipOperation.IntersectClip)
            if not painter.clipBoundingRect().isEmpty():  # else panning exposed none of it
                painter.fillRect(region.boundingRect(), QColor(_BACKGROUND))
                painter.setWorldTransform(world)
                self.selection.render(painter, bounds)
            painter.restore()
        if self.markers is not None:
            self.markers.render(painter, bounds)


class PcbViewer(QGraphicsView):
    """
    Zoomable, pannable SVG board viewer.

    - Mouse wheel: zoom centered on cursor
    - Left-button drag: pan
    - Click (no drag): emits clicked_item(item_x, item_y) in SVG item space
    - Double-click: emits double_clicked_item(item_x, item_y) in SVG item space
    """

    double_clicked_item = Signal(float, float)
    clicked_item = Signal(float, float)

    # A press/release pair closer together than this is a click, not a pan.
    _CLICK_SLOP_PX = 4
    # Parsed boards kept. Each side of the board has a viewer of its own, so with silkscreen
    # and without that makes four in all.
    _MAX_BOARDS = 2
    # Qt's 10 MB default can't hold the cached layers of a large or zoomed-in view,
    # and a layer that doesn't fit is redrawn from the SVG on every frame.
    _PIXMAP_CACHE_KB = 128 * 1024

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self._board_item: _LayerItem | None = None
        self._overlay: _OverlayItem | None = None
        self._boards: OrderedDict[Hashable, QSvgRenderer] = OrderedDict()  # recently used last
        self._board_key: Hashable = None
        self._selection_key: Hashable = None
        self._markers_svg: str = ""
        self._pan_settled = QTimer(self)
        self._pan_settled.setSingleShot(True)
        self._pan_settled.setInterval(100)
        self._pan_settled.timeout.connect(self._redraw_layers)
        self._cumulative_scale: float = 1.0
        self._fitted: bool = True  # False once the user has zoomed/panned since the last fit
        self._flipped: bool = False
        self._press_pos: QPoint | None = None

        self.setScene(self._scene)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setStyleSheet(f"background-color: {_BACKGROUND};")
        self.viewport().setAcceptDrops(False)  # leaves dropped files to the window
        self._caption = QLabel(self)  # not on the viewport, which scrolls its children
        self._caption.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._caption.setStyleSheet(
            "background: rgba(60, 60, 60, 200); color: white; font-weight: bold;"
            " padding: 3px 8px; border-radius: 3px;"
        )
        self._caption.move(8, 8)
        self._caption.hide()
        QPixmapCache.setCacheLimit(max(QPixmapCache.cacheLimit(), self._PIXMAP_CACHE_KB))

    # The view is a stack of layers sharing one viewBox. Each setter only does work
    # when its content changed, and none of them affects the zoom or pan.

    def clear_layers(self) -> None:
        """Forget every layer's content, for when another board is loaded. The next one is
        shown fitted to the view."""
        self._boards.clear()
        self._board_key = None
        self._selection_key = None
        self._markers_svg = ""
        if self._board_item is not None:
            self._board_item.board = None
            self._overlay.selection = self._overlay.markers = None
            self._redraw_layers()

    def set_board(self, key: Hashable, make_svg: Callable[[], str]) -> None:
        """Show the board layer identified by key, building it if it isn't cached."""
        if key == self._board_key:
            return
        renderer = self._boards.get(key)
        if renderer is None:
            renderer = _renderer(make_svg())
            if renderer is None:
                return
            self._boards[key] = renderer
            if len(self._boards) > self._MAX_BOARDS:
                self._boards.popitem(last=False)
        self._boards.move_to_end(key)
        first = self._board_key is None
        self._board_key = key

        if self._board_item is None:
            self._board_item = _LayerItem()
            self._scene.addItem(self._board_item)
            self._overlay = _OverlayItem(self._board_item)

        rect = QRectF(QPointF(0, 0), renderer.defaultSize().toSizeF())
        self._board_item.set_rect(rect)
        self._overlay.set_rect(rect)
        self._board_item.board = renderer
        self._board_item.update()  # invalidate the device-coordinate cache for the new content
        self._apply_flip()
        if first:
            self._fit_to_view()

    def set_selection(self, key: Hashable, make_layer: Callable[[], tuple[str, list[Box]]]) -> None:
        """Replace the boxes (SVG coordinates) of the board layer with those of another SVG."""
        if self._overlay is None or key == self._selection_key:
            return
        self._selection_key = key
        svg, self._overlay.boxes = make_layer()
        self._overlay.selection = _renderer(svg)
        self._overlay.update()

    def set_markers(self, svg: str) -> None:
        """Draw an SVG on top of everything else ("" for none)."""
        if self._overlay is None or svg == self._markers_svg:
            return
        self._markers_svg = svg
        self._overlay.markers = _renderer(svg)
        self._overlay.update()

    def set_flip(self, flipped: bool) -> None:
        """Horizontally mirror the board (use for bottom-side view)."""
        self._flipped = flipped
        self._apply_flip()
        QTimer.singleShot(0, self._fit_to_view)

    def fit_to_view(self) -> None:
        self._fit_to_view()

    def set_caption(self, text: str) -> None:
        """Label the view in its top left corner ("" for no label)."""
        self._caption.setText(text)
        self._caption.adjustSize()
        self._caption.setVisible(bool(text))

    @property
    def caption_bottom(self) -> int:
        """Lower edge of the label, 0 if there is none."""
        return self._caption.geometry().bottom() if self._caption.text() else 0

    def item_to_view(self, item_x: float, item_y: float) -> QPoint:
        """Position within this widget of a point in SVG item coordinates."""
        if self._board_item is None:
            return QPoint()
        scene_pos = self._board_item.mapToScene(item_x, item_y)
        return self.viewport().mapToParent(self.mapFromScene(scene_pos))

    def zoom_to_item_rect(self, rect: QRectF) -> None:
        """Fit the view to a rectangle given in SVG item coordinates."""
        if self._board_item is None or rect.isEmpty():
            return
        scene_rect = self._board_item.mapRectToScene(rect)
        self.fitInView(scene_rect, Qt.AspectRatioMode.KeepAspectRatio)
        self._cumulative_scale = 1.0
        self._fitted = False

    def _apply_flip(self) -> None:
        if self._board_item is None:
            return
        if self._flipped:
            w = self._board_item.rect.width()
            t = QTransform()
            t.translate(w, 0)
            t.scale(-1, 1)
            self._board_item.setTransform(t)
        else:
            self._board_item.setTransform(QTransform())
        self._scene.setSceneRect(self._board_item.mapRectToScene(self._board_item.rect))

    def _fit_to_view(self) -> None:
        if self._board_item is None:
            return
        self.resetTransform()
        self._cumulative_scale = 1.0
        rect = self._board_item.mapRectToScene(self._board_item.rect)
        self._scene.setSceneRect(rect)
        self.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)
        self._fitted = True

    # ------------------------------------------------------------------
    # Event overrides
    # ------------------------------------------------------------------

    def scrollContentsBy(self, dx: int, dy: int) -> None:  # noqa: N802 (Qt override)
        super().scrollContentsBy(dx, dy)
        # Panning shifts the cached layers and draws only the exposed strip. At a
        # fractional display scale (125%, 150%) the shift is rounded to whole pixels, so
        # the strips stop lining up by a pixel or so: redraw once the pan pauses.
        if not self.viewport().devicePixelRatioF().is_integer():
            self._pan_settled.start()

    def _redraw_layers(self) -> None:
        if self._board_item is not None:
            self._board_item.update()
            self._overlay.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)  # AnchorViewCenter keeps the centre of an adjusted view
        if self._fitted:
            self._fit_to_view()

    def wheelEvent(self, event) -> None:
        delta = event.angleDelta().y()
        if delta == 0:
            super().wheelEvent(event)
            return
        factor = _ZOOM_FACTOR if delta > 0 else 1.0 / _ZOOM_FACTOR
        new_scale = self._cumulative_scale * factor
        if _ZOOM_MIN <= new_scale <= _ZOOM_MAX:
            self._cumulative_scale = new_scale
            self.scale(factor, factor)
            self._fitted = False
            # If a board edge limited the scroll, Qt still remembers the centre it
            # asked for and would jump there on the next resize. Re-centre on what is
            # actually shown (exact, not pixel-rounded, so this does not move the view).
            vp = self.viewport()
            shown = QPointF(vp.width() / 2, vp.height() / 2)
            self.centerOn(self.viewportTransform().inverted()[0].map(shown))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.pos()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        before = (self.horizontalScrollBar().value(), self.verticalScrollBar().value())
        super().mouseMoveEvent(event)
        if before != (self.horizontalScrollBar().value(), self.verticalScrollBar().value()):
            self._fitted = False  # the drag actually panned the view

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._press_pos is not None
            and self._board_item is not None
            and (event.pos() - self._press_pos).manhattanLength() < self._CLICK_SLOP_PX
        ):
            scene_pos = self.mapToScene(event.pos())
            item_pos = self._board_item.mapFromScene(scene_pos)
            self.clicked_item.emit(item_pos.x(), item_pos.y())
        self._press_pos = None

    def mouseDoubleClickEvent(self, event) -> None:
        if self._board_item is not None and event.button() == Qt.MouseButton.LeftButton:
            scene_pos = self.mapToScene(event.pos())
            item_pos = self._board_item.mapFromScene(scene_pos)
            self.double_clicked_item.emit(item_pos.x(), item_pos.y())
        # Do not call super — removes the old fit-to-view-on-double-click behaviour

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down) and not event.modifiers():
            event.ignore()  # steps through the BOM (MainWindow) instead of scrolling
        else:
            super().keyPressEvent(event)


class PartDetails(NamedTuple):
    """What DetailsCard shows. Plain text throughout."""
    designator: str
    part_number: str
    fields: list[tuple[str, str]]  # (caption, text), in DetailsCard.CAPTIONS order
    status_color: str
    links: list[tuple[str, str]]   # (name, URL)


def _breakable(text: str) -> str:
    """Let QLabel wrap long words (footprint names), which it would otherwise cut off."""
    return re.sub(r"\S{15,}", lambda m: "\u200b".join(m[0]), text)


def rich_tooltip(text: str) -> str:
    """Plain text as a tooltip that Qt wraps, and does not take for HTML if it looks like it."""
    lines = _breakable(text).split("\n")
    return f"<qt>{'<br>'.join(map(html.escape, lines))}</qt>"


class DetailsCard(QFrame):
    """Details of one component, in a corner of a PcbViewer.

    A child of the view rather than its viewport, which moves its children when it
    scrolls. It never takes the keyboard focus, and the mouse does not reach the board
    through it.
    """

    copy_requested = Signal(str)
    link_clicked = Signal(str)
    note_requested = Signal(str)  # designator of the part whose note is to be edited

    CAPTIONS = ("Name", "Part No.", "Description", "Footprint", "Variant", "Side", "Status",
                "BOM row", "Note", "Line note")
    _IF_ANY = ("Variant", "Note", "Line note")  # left out if empty, as for most parts
    _MIN_WIDTH = 310
    _MARGIN = 8
    _MAX_CHARS = 160  # longer texts are cut short, with the rest in a tooltip
    # (right, bottom), in order of preference
    _CORNERS = ((True, False), (False, False), (True, True), (False, True))

    def __init__(self, viewer: PcbViewer) -> None:
        super().__init__(viewer)
        self._viewer = viewer
        self.part: PartDetails | None = None  # None while closed
        self._corner = self._CORNERS[0]
        self.setObjectName("detailsCard")
        self.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setStyleSheet(
            "#detailsCard { background-color: #252526; border: 1px solid #666; border-radius: 4px; }"
            "QLabel { background: transparent; color: #ddd; }"
            "QToolButton { background: #3c3c3c; color: #ddd; border: 1px solid #555;"
            " border-radius: 3px; padding: 1px 6px; }"
            "QToolButton:hover { background: #505050; }"
        )
        grid = QGridLayout(self)
        grid.setContentsMargins(10, 8, 8, 8)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(1, 1)

        self._title = self._label("font-weight: bold; font-size: 15px;")
        self._title.setWordWrap(True)
        self._copy_ref = self._button("Copy", "Copy the designator")
        self._copy_ref.clicked.connect(lambda: self.copy_requested.emit(self.part.designator))
        note = self._button("Note…", "Add or edit the note and issue flag of this part, on this unit")
        note.clicked.connect(lambda: self.note_requested.emit(self.part.designator))
        close = self._button("✕", "Close (Esc)")
        close.clicked.connect(self.close_card)
        header = QHBoxLayout()
        header.addWidget(self._title, 1)
        header.addWidget(note)
        header.addWidget(self._copy_ref)
        header.addWidget(close)
        grid.addLayout(header, 0, 0, 1, 3)

        self._values: dict[str, QLabel] = {}
        self._captions: dict[str, QLabel] = {}
        top = Qt.AlignmentFlag.AlignTop
        for row, caption in enumerate(self.CAPTIONS, 1):
            name = self._label("color: #999;")
            name.setText(caption)
            self._captions[caption] = name
            self._values[caption] = value = self._label()
            value.setWordWrap(True)
            grid.addWidget(name, row, 0, top)
            has_button = caption == "Part No."
            grid.addWidget(value, row, 1, 1, 1 if has_button else 2, top)
        self._copy_pn = self._button("Copy", "Copy the part number")
        self._copy_pn.clicked.connect(lambda: self.copy_requested.emit(self.part.part_number))
        grid.addWidget(self._copy_pn, 1 + self.CAPTIONS.index("Part No."), 2, top)
        self._links = QHBoxLayout()
        self._links.setSpacing(4)
        grid.addLayout(self._links, len(self.CAPTIONS) + 1, 0, 1, 3)

        self.hide()
        viewer.installEventFilter(self)

    def _label(self, style: str = "") -> QLabel:
        label = QLabel(self)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setStyleSheet(style)
        return label

    def _button(self, text: str, tooltip: str) -> QToolButton:
        button = QToolButton(self)
        button.setText(text)
        button.setToolTip(tooltip)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return button

    def show_part(self, part: PartDetails, clicked: QPoint | None = None) -> None:
        """Show or refresh the card, clear of the clicked point: the second click of a
        double-click has to reach the board."""
        if part != self.part:
            self._fill(part)
        if not self._place(clicked):
            self.close_card()  # no room beside the click
            return
        self.show()
        self.raise_()

    def move_to(self, viewer: PcbViewer) -> None:
        """Make another view the one the card is in. An open card stays open."""
        if viewer is self._viewer:
            return
        self._viewer.removeEventFilter(self)
        self._viewer = viewer
        self._corner = self._CORNERS[0]
        self.setParent(viewer)  # also hides it
        viewer.installEventFilter(self)
        if self.part is not None:
            self.show_part(self.part)

    def close_card(self) -> None:
        self.part = None
        self.hide()

    def _fill(self, part: PartDetails) -> None:
        old_links = self.part.links if self.part is not None else []
        self.part = part
        self._title.setText(_breakable(part.designator))
        for caption, text in part.fields:
            label = self._values[caption]
            cut = len(text) > self._MAX_CHARS
            label.setText(_breakable(text[:self._MAX_CHARS] + "…" if cut else text) or "—")
            label.setToolTip(rich_tooltip(text) if cut else "")
            if caption in self._IF_ANY:
                label.setVisible(bool(text))
                self._captions[caption].setVisible(bool(text))
        self._values["Status"].setStyleSheet(f"color: {part.status_color};")
        self._copy_pn.setVisible(bool(part.part_number))
        if part.links != old_links:
            while (item := self._links.takeAt(0)) is not None:
                if item.widget() is not None:
                    item.widget().hide()
                    item.widget().deleteLater()
            for name, url in part.links:
                button = self._button(name, url)
                button.clicked.connect(lambda _checked=False, u=url: self.link_clicked.emit(u))
                self._links.addWidget(button)
                button.show()  # else the layout leaves it out of the size of an open card
            self._links.addStretch(1)

    def _place(self, avoid: QPoint | None = None) -> bool:
        """Move to a corner that leaves the point free, staying put if possible. False if
        there is none, or the view is too narrow for the card."""
        self.ensurePolished()
        self.layout().activate()
        width = max(self._MIN_WIDTH, self.layout().totalMinimumSize().width())
        self.resize(width, self.layout().totalHeightForWidth(width))
        m = self._MARGIN
        area = self._viewer.viewport().geometry().adjusted(m, m, -m, -m)
        if width > area.width():
            return False
        for corner in (self._corner, *self._CORNERS):
            right, bottom = corner
            rect = QRect(QPoint(0, 0), self.size())
            rect.moveLeft(area.right() - rect.width() + 1 if right else area.left())
            rect.moveTop(area.bottom() - rect.height() + 1 if bottom else area.top())
            if not right and not bottom:
                rect.moveTop(max(rect.top(), self._viewer.caption_bottom + m))
            if avoid is None or not rect.adjusted(-m, -m, m, m).contains(avoid):
                self._corner = corner
                self.move(rect.topLeft())
                return True
        return False

    def _refit(self) -> None:
        if self.part is not None and not self._place():
            self.close_card()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 (Qt override)
        if event.type() == QEvent.Type.Resize and self.part is not None:
            QTimer.singleShot(0, self._refit)  # once the viewport has its new size
        return super().eventFilter(watched, event)
