"""widgets.py — Small general-purpose Qt widgets and layouts of the desktop app."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import QComboBox, QLayout, QPushButton, QWidget


class NoWheelComboBox(QComboBox):
    """Ignores the mouse wheel, which would switch units, or reorder the BOM, by accident
    while scrolling."""

    def wheelEvent(self, event) -> None:  # noqa: N802 (Qt override)
        event.ignore()


class ToggleButton(QPushButton):
    """A checkable button, filled and bold while checked.

    Qt sizes a button for the font of its unchecked state, which cuts off the wider bold
    text. This one always has room for the bold text, so it neither clips nor changes size.
    """

    _STYLE = """
    QPushButton {
        padding: 4px 10px;
        border: 1px solid #666;
        border-radius: 3px;
    }
    QPushButton:checked {
        background-color: #0078d4;
        color: white;
        border-color: #005a9e;
        font-weight: bold;
    }
    """

    def __init__(self, text: str, checked: bool = False) -> None:
        super().__init__(text)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setStyleSheet(self._STYLE)

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        size = super().sizeHint()
        bold = QFont(self.font())
        bold.setBold(True)
        extra = (QFontMetrics(bold).horizontalAdvance(self.text())
                 - self.fontMetrics().horizontalAdvance(self.text()))
        return size + QSize(max(extra, 0) + 2, 0)  # 2: rounding at fractional display scales

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        return self.sizeHint()


class FlowLayout(QLayout):
    """Lays widgets left-to-right and wraps them onto new rows as width runs out.

    Used for the main controls in place of a QToolBar: on narrow windows the
    buttons flow onto additional rows — all staying visible and directly
    clickable — instead of collapsing into the hard-to-use overflow ('>>')
    popup that QToolBar shows when its items don't fit on one line.

    Items are centred vertically in their row. Those that want to expand, such as a
    QLineEdit, take the width left over in it, up to their maximum.
    """

    def __init__(self, parent=None, margin: int = 4, hspacing: int = 6,
                 vspacing: int = 4) -> None:
        super().__init__(parent)
        self._items: list = []
        self._hspace = hspacing
        self._vspace = vspacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item) -> None:  # noqa: N802 (Qt override)
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802 (Qt override)
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):  # noqa: N802 (Qt override)
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):  # noqa: N802 (Qt override)
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802 (Qt override)
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 (Qt override)
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802 (Qt override)
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        """Everything on one row. Qt takes the height for this width as the least a window
        needs, so with the minimum size, which has the most rows, it could not be made low."""
        sizes = [item.sizeHint() for item in self._items]
        width = sum(size.width() + self._hspace for size in sizes) - self._hspace
        height = max((size.height() for size in sizes), default=0)
        margins = self.contentsMargins()
        return QSize(max(width, 0) + margins.left() + margins.right(),
                     height + margins.top() + margins.bottom())

    def minimumSize(self) -> QSize:  # noqa: N802 (Qt override)
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(margins.left() + margins.right(),
                      margins.top() + margins.bottom())
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        area = rect.marginsRemoved(self.contentsMargins())
        rows: list[list] = [[]]  # of (item, its size)
        used = 0
        for item in self._items:
            size = item.sizeHint()
            if rows[-1] and used + size.width() > area.width():
                rows.append([])
                used = 0
            rows[-1].append((item, size))
            used += size.width() + self._hspace

        y = area.y()
        for row in rows:
            height = max((size.height() for _item, size in row), default=0)
            if not test_only:
                self._place_row(row, area, y, height)
            y += height + self._vspace
        return y - self._vspace - rect.y() + self.contentsMargins().bottom()

    def _place_row(self, row: list, area: QRect, y: int, height: int) -> None:
        spare = area.width() - sum(size.width() + self._hspace for _item, size in row) + self._hspace
        x = area.x()
        for item, size in row:
            if spare > 0 and item.expandingDirections() & Qt.Orientation.Horizontal:
                extra = min(spare, max(item.maximumSize().width() - size.width(), 0))
                size = QSize(size.width() + extra, size.height())
                spare -= extra
            item.setGeometry(QRect(QPoint(x, y + (height - size.height()) // 2), size))
            x += size.width() + self._hspace


class FlowBar(QWidget):
    """Holds a FlowLayout and is always as high as its rows. Inside a QSplitter, which does not
    ask for the height that goes with a width, the lower rows could end up under other widgets."""

    def __init__(self) -> None:
        super().__init__()
        self.flow = FlowLayout(self, margin=0)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().resizeEvent(event)
        self.setFixedHeight(self.flow.heightForWidth(self.width()))
