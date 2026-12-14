"""Inline result bar ("Moved 179 files to Trash · Undo") like Explorer's toast."""

from __future__ import annotations

from typing import Callable, Optional

import qtawesome as qta
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget

_TONES = {
    "ok": ("#ECFDF5", "#A7F3D0", "#065F46", "mdi.check-circle", "#059669"),
    "warn": ("#FFFBEB", "#FDE68A", "#92400E", "mdi.alert-circle", "#D97706"),
}


class FeedbackBar(QFrame):
    """Hidden until ``show_message``; optional action button (e.g. Undo)."""

    def __init__(self, parent: Optional[QWidget] = None, *, timeout_ms: int = 45_000) -> None:
        super().__init__(parent)
        self._timeout_ms = timeout_ms
        self._action: Optional[Callable[[], None]] = None
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 4, 6, 4)
        self._icon = QLabel()
        row.addWidget(self._icon)
        self.text = QLabel("")
        self.text.setWordWrap(True)
        row.addWidget(self.text, 1)
        self.action_button = QPushButton("Undo")
        self.action_button.setCursor(Qt.PointingHandCursor)
        self.action_button.clicked.connect(self._on_action)
        row.addWidget(self.action_button)
        close = QPushButton("✕")
        close.setCursor(Qt.PointingHandCursor)
        close.setObjectName("fbClose")
        close.clicked.connect(self.dismiss)
        row.addWidget(close)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.dismiss)
        self._tone("ok")
        self.hide()

    def _tone(self, tone: str) -> None:
        bg, border, ink, icon, icon_color = _TONES.get(tone, _TONES["ok"])
        self.setStyleSheet(
            f"FeedbackBar{{background:{bg};border:1px solid {border};border-radius:6px;}}"
            f"QLabel{{border:none;background:transparent;color:{ink};"
            "font-size:12px;font-family:'Segoe UI';}"
            "QPushButton{border:none;background:transparent;color:#0077C5;"
            "font-size:12px;font-weight:600;font-family:'Segoe UI';padding:2px 8px;}"
            "QPushButton:hover{text-decoration:underline;}"
            "QPushButton#fbClose{color:#6B7280;font-weight:400;}"
        )
        self._icon.setPixmap(qta.icon(icon, color=icon_color).pixmap(16, 16))

    def show_message(
        self,
        text: str,
        *,
        action: Optional[Callable[[], None]] = None,
        action_label: str = "Undo",
        tone: str = "ok",
    ) -> None:
        self._tone(tone)
        self.text.setText(text)
        self._action = action
        self.action_button.setText(action_label)
        self.action_button.setVisible(action is not None)
        self.show()
        self._timer.start(self._timeout_ms)

    def dismiss(self) -> None:
        self._timer.stop()
        self._action = None
        self.hide()

    def _on_action(self) -> None:
        action = self._action
        self.dismiss()
        if action is not None:
            action()
