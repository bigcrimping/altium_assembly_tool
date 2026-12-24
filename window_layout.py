"""window_layout.py — What the desktop window remembers of its layout between sessions."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QRect, QSettings, Qt, QTimer
from PySide6.QtWidgets import QApplication, QMainWindow, QSplitter, QTableWidget

DEFAULT_SIZE = (1400, 900)
_MIN_SIZE = (300, 200)     # a stored window smaller than this is taken for a corrupt value
_MAX_COORD = 100_000
_TITLE_BAR = 32            # kept free above the window's contents, to move it by


def read_bool(settings: QSettings, key: str, default: bool) -> bool:
    """A stored toggle, or the default if there is none or it is not a boolean."""
    return {"true": True, "false": False}.get(str(settings.value(key)).lower(), default)


def _read_ints(settings: QSettings, key: str, count: int) -> list[int] | None:
    """A stored comma-separated list of integers, None if there is none or it is corrupt."""
    try:
        numbers = [int(n) for n in str(settings.value(key)).split(",")]
    except ValueError:
        return None
    return numbers if len(numbers) == count and max(map(abs, numbers)) <= _MAX_COORD else None


def _write_ints(settings: QSettings, key: str, numbers) -> None:
    settings.setValue(key, ",".join(map(str, numbers)))


def on_screen(rect: QRect, screens: list[QRect]) -> QRect:
    """The rectangle, moved and shrunk as needed to lie on the screen that has most of it.
    If none has any of it (its monitor is gone), it is centred on the first."""
    def overlap(screen: QRect) -> int:
        part = rect.intersected(screen)
        return part.width() * part.height() if part.isValid() else 0

    screen = max(screens, key=overlap)
    room = screen.adjusted(0, _TITLE_BAR, 0, 0)
    placed = QRect(rect.topLeft(), rect.size().boundedTo(room.size()))
    if not overlap(screen):
        placed.moveCenter(room.center())
    placed.moveLeft(min(max(placed.left(), room.left()), room.right() - placed.width() + 1))
    placed.moveTop(min(max(placed.top(), room.top()), room.bottom() - placed.height() + 1))
    return placed


class WindowLayout(QObject):
    """Remembers the geometry of the window, the splitter position, and the widths of the
    BOM columns if the user changed them. Saves shortly after a change, and in save()."""

    # Share of the table's width of each column but the last, which takes the rest
    COLUMN_SHARES = (0.03, 0.05, 0.05, 0.06, 0.18, 0.18, 0.23)
    SPLIT = (650, 250)  # board : BOM

    def __init__(self, window: QMainWindow, splitter: QSplitter, table: QTableWidget,
                 settings: QSettings) -> None:
        super().__init__(window)
        self._window = window
        self._splitter = splitter
        self._table = table
        self._settings = settings
        self._shown = False
        self._sizing_columns = False
        widths = _read_ints(settings, "columnWidths", len(self.COLUMN_SHARES))
        if widths and not all(10 <= w <= 5000 for w in widths):
            widths = None
        self._custom_columns = widths is not None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.save)

        self._restore_geometry()
        if widths:
            self._set_columns(widths)
        window.installEventFilter(self)
        splitter.splitterMoved.connect(self._on_splitter_moved)
        table.horizontalHeader().sectionResized.connect(self._on_column_resized)

    def save(self) -> None:
        """Store the geometry now. The rest is stored with it, once the user changed it."""
        self._timer.stop()
        if self._window.isMinimized():
            return
        self._settings.setValue("windowMaximized", self._window.isMaximized())
        _write_ints(self._settings, "windowGeometry", self._window.normalGeometry().getRect())
        if self._custom_columns:
            _write_ints(self._settings, "columnWidths",
                        map(self._table.columnWidth, range(len(self.COLUMN_SHARES))))

    def reset(self) -> None:
        """Forget the layout and go back to the default one."""
        for key in ("windowGeometry", "windowMaximized", "splitter", "columnWidths"):
            self._settings.remove(key)
        self._custom_columns = False
        if self._window.isMaximized() or self._window.isFullScreen():
            self._window.showNormal()
        screen = self._window.screen().availableGeometry()
        rect = QRect(0, 0, *DEFAULT_SIZE)
        rect.moveCenter(screen.center())
        self._window.setGeometry(on_screen(rect, [screen]))
        QTimer.singleShot(0, self._apply_defaults)  # once everything has its new size

    def apply_columns(self) -> None:
        """Set the default column widths, unless the user has chosen others."""
        width = self._table.viewport().width()
        if width > 0 and not self._custom_columns:
            self._set_columns([int(width * share) for share in self.COLUMN_SHARES])

    def _apply_defaults(self) -> None:
        self._splitter.setSizes(self.SPLIT)
        self.apply_columns()

    def _set_columns(self, widths: list[int]) -> None:
        self._sizing_columns = True
        for column, width in enumerate(widths):
            self._table.setColumnWidth(column, width)
        self._sizing_columns = False

    def _restore_geometry(self) -> None:
        self._window.resize(*DEFAULT_SIZE)
        geometry = _read_ints(self._settings, "windowGeometry", 4)
        if geometry and geometry[2] >= _MIN_SIZE[0] and geometry[3] >= _MIN_SIZE[1]:
            screens = [QApplication.primaryScreen(), *QApplication.screens()]
            self._window.setGeometry(
                on_screen(QRect(*geometry), [s.availableGeometry() for s in screens]))
        if read_bool(self._settings, "windowMaximized", False):
            self._window.setWindowState(Qt.WindowState.WindowMaximized)

    def _restore_splitter(self) -> None:
        try:
            share = float(self._settings.value("splitter"))
        except (TypeError, ValueError):
            return
        if 0 <= share <= 1:  # not NaN either
            self._splitter.setSizes([round(share * 10_000), round((1 - share) * 10_000)])

    def _on_splitter_moved(self) -> None:
        sizes = self._splitter.sizes()
        self._settings.setValue("splitter", f"{sizes[0] / (sum(sizes) or 1):.4f}")

    def _on_column_resized(self, column: int) -> None:
        # The last column follows the others and the window
        if not self._sizing_columns and column < len(self.COLUMN_SHARES):
            self._custom_columns = True
            self._timer.start()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 (Qt override)
        kind = event.type()
        if kind == QEvent.Type.Show and not self._shown:
            self._shown = True
            QTimer.singleShot(0, self._restore_splitter)  # once it has its full height
        elif self._shown and kind in (QEvent.Type.Move, QEvent.Type.Resize,
                                      QEvent.Type.WindowStateChange):
            self._timer.start()
        return super().eventFilter(watched, event)
