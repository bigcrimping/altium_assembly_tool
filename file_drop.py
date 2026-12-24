"""file_drop.py — Opening files by dropping them anywhere on the desktop window."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import NamedTuple

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QMainWindow, QWidget


class DroppedFiles(NamedTuple):
    """The files of one drop, at most one of each kind."""
    board: Path | None = None    # .PcbDoc
    project: Path | None = None  # .PrjPcb
    state: Path | None = None    # .popstate.json or another .json
    ignored: tuple[str, ...] = ()  # names of the rest

    @classmethod
    def of(cls, paths: Iterable[Path]) -> "DroppedFiles":
        found: dict[str, Path] = {}
        ignored = []
        for path in paths:
            name = path.name.lower()
            kind = {".pcbdoc": "board", ".prjpcb": "project", ".json": "state"}.get(path.suffix.lower())
            if name.endswith(".anchors.json"):  # belongs next to the board, see the README
                kind = None
            if kind is None or kind in found or not path.is_file():
                ignored.append(path.name or str(path))
            else:
                found[kind] = path
        return cls(**found, ignored=tuple(ignored))

    @property
    def any(self) -> bool:
        return bool(self.board or self.project or self.state)

    @property
    def ignored_note(self) -> str:
        return f"Ignored: {', '.join(self.ignored)}" if self.ignored else ""


class FileDrop(QObject):
    """Takes files dropped on a window or any widget in it, and shows a hint over `area`
    while they are dragged.

    refuse returns why the files can't be opened now, or "". open_files gets the files after
    the drop is over: the program they come from is blocked until then.
    """

    def __init__(self, window: QMainWindow, area: QWidget,
                 refuse: Callable[[DroppedFiles], str],
                 open_files: Callable[[DroppedFiles], None]) -> None:
        super().__init__(window)
        self._window = window
        self._area = area
        self._refuse = refuse
        self._open_files = open_files
        self._files = DroppedFiles()  # those being dragged
        self._hint = QLabel(window)
        self._hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hint.setTextFormat(Qt.TextFormat.PlainText)
        self._hint.setWordWrap(True)
        self._hint.setStyleSheet(
            "background: rgba(0, 60, 110, 170); color: white; font-size: 18px;"
            " border: 3px dashed #56B4E9; border-radius: 8px;"
        )
        self._hint.hide()
        # A drag goes to the innermost widget that accepts drops, and to its parents if that
        # one ignores it. Text fields do accept them, for text.
        window.setAcceptDrops(True)
        window.installEventFilter(self)
        self._fields = window.findChildren(QLineEdit)
        for field in self._fields:
            field.installEventFilter(self)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 (Qt override)
        kind = event.type()
        if watched in self._fields:
            if kind == QEvent.Type.DragEnter and event.mimeData().hasUrls():
                event.ignore()
                return True
        elif kind == QEvent.Type.DragEnter:
            self._on_enter(event)
            return True
        elif kind == QEvent.Type.DragMove:
            self._take(event)
            return True
        elif kind == QEvent.Type.DragLeave:
            self._hint.hide()
        elif kind == QEvent.Type.Drop:
            self._hint.hide()
            self._take(event)
            QTimer.singleShot(0, lambda files=self._files: self._on_dropped(files))
            return True
        return super().eventFilter(watched, event)

    @staticmethod
    def _take(event) -> None:
        # Never the proposed action: Explorer deletes the files after a "move"
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()

    def _on_enter(self, event) -> None:
        event.ignore()
        if not event.mimeData().hasUrls():
            return
        self._files = DroppedFiles.of(
            Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile())
        refusal = self._refusal(self._files)
        if refusal:
            self._window.statusBar().showMessage(refusal)
            return
        self._take(event)
        lines = [f"{what}{path.name}" for what, path in (
            ("", self._files.board), ("Project ", self._files.project),
            ("Progress ", self._files.state)) if path]
        self._hint.setText("\n".join(["Drop to open", *lines, self._files.ignored_note]).strip())
        self._hint.setGeometry(QRect(self._area.mapTo(self._window, QPoint(0, 0)),
                                     self._area.size()).adjusted(12, 12, -12, -12))
        self._hint.show()
        self._hint.raise_()

    def _refusal(self, files: DroppedFiles) -> str:
        if not files.any:
            return " — ".join(filter(None, (
                "Drop a .PcbDoc, .PrjPcb or .popstate.json file", files.ignored_note)))
        reason = self._refuse(files)
        if not reason and QApplication.activeModalWidget() is not None:
            reason = "Close the open dialog first."
        return reason

    def _on_dropped(self, files: DroppedFiles) -> None:
        refusal = self._refusal(files)  # a load may have begun during the drag
        if refusal:
            self._window.statusBar().showMessage(refusal)
            return
        self._window.activateWindow()
        self._open_files(files)
