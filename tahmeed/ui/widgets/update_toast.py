"""VS Code-style "update available" card pinned to a window's bottom-right."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from tahmeed.config import APP_NAME, APP_VERSION

_BLUE = "#0078D4"
_INK = "#111827"
_MUTED = "#6B7280"
_BORDER = "#E5E7EB"

# Distance from the window's right / bottom edge (clears the status strip).
_MARGIN_X = 18
_MARGIN_Y = 40


class UpdateToast(QFrame):
    update_clicked = Signal()
    dismissed = Signal()

    def __init__(self, host: QWidget, version: str) -> None:
        super().__init__(host)
        self.version = version
        self._host = host
        self.setObjectName("updateToast")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFixedWidth(340)
        self.setStyleSheet(
            f"QFrame#updateToast {{ background: #FFFFFF; border: 1px solid {_BORDER};"
            " border-radius: 8px; }"
            "QLabel { background: transparent; border: none; font-family: 'Segoe UI'; }"
        )
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(15, 23, 42, 60))
        self.setGraphicsEffect(shadow)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 10, 12)
        root.setSpacing(4)

        head = QHBoxLayout()
        head.setSpacing(8)
        dot = QLabel("●")
        dot.setStyleSheet(f"color: {_BLUE}; font-size: 10px;")
        head.addWidget(dot, 0, Qt.AlignVCenter)
        title = QLabel("Update available")
        title.setStyleSheet(f"color: {_INK}; font-size: 13px; font-weight: 600;")
        head.addWidget(title, 1)
        close = QPushButton("✕")
        close.setObjectName("toastClose")
        close.setCursor(Qt.PointingHandCursor)
        close.setFixedSize(24, 24)
        close.setToolTip("Dismiss")
        close.setStyleSheet(
            f"QPushButton#toastClose {{ background: transparent; color: {_MUTED};"
            " border: none; border-radius: 4px; font-size: 12px; padding: 0; }"
            "QPushButton#toastClose:hover { background: #F3F4F6; color: #111827; }"
        )
        close.clicked.connect(self.dismissed.emit)
        head.addWidget(close, 0, Qt.AlignTop)
        root.addLayout(head)

        body = QLabel(
            f"{APP_NAME} <b>{version}</b> is ready to download "
            f"(you have {APP_VERSION})."
        )
        body.setWordWrap(True)
        body.setStyleSheet(f"color: {_MUTED}; font-size: 12px;")
        root.addWidget(body)
        root.addSpacing(6)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 6, 0)
        buttons.setSpacing(8)
        buttons.addStretch(1)
        later = QPushButton("Later")
        later.setObjectName("toastLater")
        later.setCursor(Qt.PointingHandCursor)
        later.setStyleSheet(
            f"QPushButton#toastLater {{ background: #FFFFFF; color: {_INK};"
            f" border: 1px solid {_BORDER}; border-radius: 5px; padding: 0 16px;"
            " min-height: 30px; max-height: 30px; font-size: 12px;"
            " font-family: 'Segoe UI'; }"
            "QPushButton#toastLater:hover { background: #F4F6F8; }"
        )
        later.clicked.connect(self.dismissed.emit)
        buttons.addWidget(later)
        update = QPushButton("Update now")
        update.setObjectName("toastUpdate")
        update.setCursor(Qt.PointingHandCursor)
        update.setStyleSheet(
            f"QPushButton#toastUpdate {{ background: {_BLUE}; color: #FFFFFF;"
            " border: none; border-radius: 5px; padding: 0 16px;"
            " min-height: 32px; max-height: 32px; font-size: 12px;"
            " font-weight: 600; font-family: 'Segoe UI'; }"
            "QPushButton#toastUpdate:hover { background: #005EA3; }"
        )
        update.clicked.connect(self.update_clicked.emit)
        buttons.addWidget(update)
        root.addLayout(buttons)

        host.installEventFilter(self)

    def popup(self) -> None:
        self.adjustSize()
        self._reposition()
        self.show()
        self.raise_()

    def _reposition(self) -> None:
        host = self._host
        self.move(
            max(0, host.width() - self.width() - _MARGIN_X),
            max(0, host.height() - self.height() - _MARGIN_Y),
        )

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self._host and event.type() in (QEvent.Resize, QEvent.Show):
            self._reposition()
            self.raise_()
        return False
