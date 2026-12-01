"""
A dimmed overlay over the mod panes that shows RimSort's loading animation.

RimSort normally shows its loading animation inside the Mod info panel. In the
MO2 layout that panel is a tab that is usually hidden, so the animation (and
any "working" text) is shown here instead, centred over both panes.
"""

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QColor, QPainter, QPaintEvent
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout, QWidget


class LoadingOverlay(QWidget):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("mo2LoadingOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        outer = QVBoxLayout(self)
        outer.addStretch(1)
        self.box = QFrame()
        self.box.setObjectName("mo2LoadingBox")
        self.box.setFixedWidth(360)
        self.content = QVBoxLayout(self.box)
        self.content.setContentsMargins(16, 16, 16, 16)
        self.message = QLabel()
        self.message.setObjectName("loadingAnimationString")
        self.message.setWordWrap(True)
        self.message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message.hide()
        self.content.addWidget(self.message)
        outer.addWidget(self.box, 0, Qt.AlignmentFlag.AlignHCenter)
        outer.addStretch(1)
        parent.installEventFilter(self)
        self.hide()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.parent() and event.type() == QEvent.Type.Resize:
            self._cover()
        return False

    def _cover(self) -> None:
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())

    def open(self) -> None:
        self._cover()
        self.show()
        self.raise_()

    def show_message(self, text: str) -> None:
        """Show just a text message, painted immediately (for blocking work)."""
        self.message.setText(text)
        self.message.show()
        self.open()
        self.repaint()

    def close_overlay(self) -> None:
        self.message.hide()
        self.hide()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 140))
        painter.end()
