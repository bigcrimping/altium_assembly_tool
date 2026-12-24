"""note_editor.py — The desktop app's editor of a note, and pictures of the note markers."""
from __future__ import annotations

from PySide6.QtCore import QByteArray, QEvent, QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from notes import FLAGS, MAX_NOTE, Note, icon_svg, style


def note_pixmap(flag: str, size: int, ratio: float) -> QPixmap:
    """The marker of a flag ("" for a note without one), size pixels across."""
    pixmap = QPixmap(QSize(size, size) * ratio)
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(QByteArray(icon_svg(flag).encode("utf-8"))).render(painter)
    painter.end()
    return pixmap


class NoteEditor(QDialog):
    """Edits the flag and text of a note. It is modal, so typing in it can't reach the
    shortcuts of the main window. Nothing changes until it is saved: Esc also takes back
    what Clear removed."""

    def __init__(self, parent: QWidget, title: str, subject: str, note: Note) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        layout = QVBoxLayout(self)
        name = QLabel(subject)
        name.setTextFormat(Qt.TextFormat.PlainText)
        name.setWordWrap(True)
        name.setStyleSheet("font-weight: bold;")
        layout.addWidget(name)

        flags = QHBoxLayout()
        self._flags = QButtonGroup(self)
        self._flag_of: list[str] = ["", *FLAGS]
        if note.flag not in self._flag_of:  # of a newer version
            self._flag_of.append(note.flag)
        for i, flag in enumerate(self._flag_of):
            button = QRadioButton(style(flag).label if flag else "No flag")
            if flag:
                button.setIcon(QIcon(note_pixmap(flag, 16, self.devicePixelRatioF())))
            button.setChecked(flag == note.flag)
            self._flags.addButton(button, i)
            flags.addWidget(button)
        flags.addStretch(1)
        layout.addLayout(flags)

        self._text = QPlainTextEdit(note.text)
        self._text.setPlaceholderText("Note (optional)")
        self._text.setTabChangesFocus(True)
        self._text.setFixedHeight(self._text.fontMetrics().lineSpacing() * 4 + 12)
        self._text.installEventFilter(self)
        self._text.textChanged.connect(self._check)
        layout.addWidget(self._text)

        self._hint = QLabel()
        clear = QPushButton("Clear")
        clear.setToolTip("Empty the note, which removes it once saved")
        cancel = QPushButton("Cancel")
        cancel.setToolTip("Leave the note as it was (Esc)")
        self._save = QPushButton("Save")
        self._save.setToolTip("Enter or Ctrl+Enter")
        self._save.setDefault(True)
        clear.clicked.connect(self._on_clear)
        cancel.clicked.connect(self.reject)
        self._save.clicked.connect(self.accept)
        buttons = QHBoxLayout()
        buttons.addWidget(self._hint, 1)
        for button in (clear, cancel, self._save):
            buttons.addWidget(button)
        layout.addLayout(buttons)

        self._text.moveCursor(self._text.textCursor().MoveOperation.End)
        self._text.setFocus()
        self._check()

    @property
    def flag(self) -> str:
        return self._flag_of[self._flags.checkedId()]

    @property
    def text(self) -> str:
        return self._text.toPlainText()

    def _check(self) -> None:
        size = self._text.document().characterCount() - 1  # in UTF-16 units; one is Qt's own
        fits = size <= MAX_NOTE
        self._hint.setText(f"{size}/{MAX_NOTE}   Enter saves, Shift+Enter starts a new line"
                           if fits else f"{size}/{MAX_NOTE} — too long to save")
        self._hint.setStyleSheet("" if fits else "color: #D55E00; font-weight: bold;")
        self._save.setEnabled(fits)

    def _on_clear(self) -> None:
        self._flags.button(0).setChecked(True)
        cursor = self._text.textCursor()  # unlike clear(), can be undone with Ctrl+Z
        cursor.select(cursor.SelectionType.Document)
        cursor.removeSelectedText()
        self._text.setFocus()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 (Qt override)
        if (event.type() == QEvent.Type.KeyPress
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            if self._save.isEnabled() and not event.isAutoRepeat():
                self.accept()
            return True
        return super().eventFilter(watched, event)
