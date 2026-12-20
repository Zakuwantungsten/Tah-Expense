"""Proof search (Phase 6): a box in the Proof header with a drop-down list.

Typing filters the Proof tables as you go (``filter_changed``): any cell,
any part of it — "t211" finds T211 ELV, "300000" finds 300,000. Enter also
searches all the kept chat (refs, phones, trucks, control numbers, words):
results come grouped as Payments · Messages · Files, each with its day and
the register row it is linked to; picking one jumps to that day and opens
its full context.
Agreed with the user in place of a canvas screen (none was drawn).
"""

from __future__ import annotations

import html
from datetime import date
from typing import Any

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QApplication,
    QVBoxLayout,
    QWidget,
)

from tahmeed.services import proof_service
from tahmeed.ui.accountant.proof import style as S


def _day(day: str | None) -> str:
    try:
        d = date.fromisoformat(day or "")
    except ValueError:
        return day or ""
    return f"{d.day} {d:%b}"


def _rows_text(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return ""
    r = rows[0]
    first = " ".join(x for x in (r.get("truck"), r.get("description")) if x)
    more = f" + {len(rows) - 1} more" if len(rows) > 1 else ""
    return f"→ row {first}{more}"


class _Hit(QFrame):
    clicked = Signal()

    def __init__(self, title: str, detail: str, link: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("hit")
        self.setCursor(Qt.PointingHandCursor)
        self.setStyleSheet(
            "QFrame#hit { background:#fff; border:none; border-radius:6px; }"
            f"QFrame#hit:hover {{ background:{S.SELECTED}; }}"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(1)
        t = S.label("", size=12, weight=600)
        t.setTextFormat(Qt.RichText)
        t.setText(title)
        lay.addWidget(t)
        if detail:
            d = S.label(detail, size=11, color=S.TEXT_3, wrap=True)
            d.setTextFormat(Qt.PlainText)
            lay.addWidget(d)
        if link:
            lay.addWidget(S.label(link, size=11, color="#14632F", wrap=True))
        for w in self.findChildren(QLabel):
            w.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        if e.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(e)


class SearchPopup(QFrame):
    """The drop-down under the search box (a child of the page, so typing
    keeps the focus in the box)."""

    picked = Signal(str, object)  # kind ("payment" | "message" | "file"), hit

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("searchPop")
        self.setStyleSheet(
            f"QFrame#searchPop {{ background:#fff; border:1px solid {S.INPUT_BORDER}; border-radius:10px; }}"
        )
        self.setFixedWidth(460)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea { background:#fff; border:none; }")
        outer.addWidget(self.scroll)
        self.owner: QWidget | None = None  # the search box (clicks on it keep the list)
        self.hide()

    # a click anywhere else closes the list (watched only while it is open)
    def showEvent(self, e) -> None:  # noqa: N802
        QApplication.instance().installEventFilter(self)
        super().showEvent(e)

    def hideEvent(self, e) -> None:  # noqa: N802
        QApplication.instance().removeEventFilter(self)
        super().hideEvent(e)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() == QEvent.MouseButtonPress and isinstance(obj, QWidget) and obj.isWindow() is False:
            inside = any(w is not None and (obj is w or w.isAncestorOf(obj)) for w in (self, self.owner))
            if not inside:
                self.hide()
        return False

    def show_text(self, text: str) -> None:
        body = QWidget()
        body.setStyleSheet("background:#fff;")
        lay = QVBoxLayout(body)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.addWidget(S.label(text, color=S.MUTED, wrap=True))
        self.scroll.setWidget(body)
        self.setFixedHeight(60)
        self.show()
        self.raise_()

    def show_results(self, res: dict[str, Any]) -> int:
        body = QWidget()
        body.setStyleSheet("background:#fff;")
        lay = QVBoxLayout(body)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        n = 0
        sections = (
            ("Payments", "payment", res.get("payments") or []),
            ("Messages", "message", res.get("messages") or []),
            ("Files", "file", res.get("files") or []),
        )
        for title, kind, hits in sections:
            if not hits:
                continue
            head = S.label(title.upper(), size=10, weight=700, color=S.MUTED)
            head.setContentsMargins(8, 6, 8, 2)
            lay.addWidget(head)
            for h in hits:
                lay.addWidget(self._hit(kind, h))
                n += 1
        if res.get("more_days"):
            lay.addWidget(S.label(f"  Rows shown for the {len(res.get('days_mapped') or [])} latest days only",
                                  size=10, color=S.MUTED))
        lay.addStretch()
        if not n:
            self.show_text(f"Nothing in the kept chat matches “{res.get('q') or ''}”.")
            return 0
        self.scroll.setWidget(body)
        self.setFixedHeight(min(420, body.sizeHint().height() + 16))
        self.show()
        self.raise_()
        return n

    def _hit(self, kind: str, h: dict[str, Any]) -> _Hit:
        e = html.escape
        if kind == "payment":
            title = (f"{e(h['ref'])} · <span style='font-weight:400'>{_day(h.get('day'))} {e(h.get('time') or '')}"
                     f" · TZS {S.money(h.get('amount'))}</span>")
            detail = f"to {h.get('payee') or '—'}" + (f" · posted by {h['posted_by']}" if h.get("posted_by") else "")
            link = _rows_text(h.get("rows") or []) or (
                "Not linked to a register row" if h.get("status") == "not_linked" else "")
        elif kind == "message":
            title = (f"{e(h.get('sender') or '—')} · <span style='font-weight:400'>{_day(h.get('day'))} "
                     f"{e(h.get('time') or '')}</span>")
            detail = h.get("snippet") or ""
            link = _rows_text(h.get("rows") or [])
        else:
            title = (f"{e(h.get('name') or h['sha256'][:12])} · <span style='font-weight:400'>"
                     f"{_day(h.get('day'))}</span>")
            detail = h.get("snippet") or ""
            link = _rows_text(h.get("rows") or []) or (f"payment {h['payment_ref']}" if h.get("payment_ref") else "")
        w = _Hit(title, detail, link)
        w.clicked.connect(lambda k=kind, hit=h: self.picked.emit(k, hit))
        return w


class SearchBox(QFrame):
    """The canvas-style search field (as in the Link dialog) and its drop-down."""

    picked = Signal(str, object)
    filter_changed = Signal(str)  # the text to filter the tables with

    def __init__(self, page: QWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._page = page
        self.setObjectName("proofSearch")
        self.setStyleSheet(
            f"QFrame#proofSearch {{ border:1px solid {S.INPUT_BORDER}; border-radius:6px; background:#fff; }}"
        )
        # Gives way on a narrow window instead of running under the buttons.
        self.setMinimumWidth(170)
        self.setMaximumWidth(300)
        self.setFixedHeight(S.HEAD_H)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 0, 10, 0)
        lay.setSpacing(6)
        self.edit = QLineEdit()  # the input starts at the left edge: no "Search" label before it
        self.edit.setPlaceholderText("Search table · Enter: all chat")
        self.edit.setToolTip("Typing filters the table you are on (truck, ref, amount, name…).\n"
                             "Press Enter to also search all the kept chat.\n"
                             "▾ on a column filters · highlight, then right-click for actions.")
        self.edit.setClearButtonEnabled(True)
        self.edit.setStyleSheet(
            f"QLineEdit {{ font:13px {S.FONT}; border:none; padding:6px 0; background:transparent; color:{S.TEXT}; }}"
        )
        lay.addWidget(self.edit, 1)
        self.popup = SearchPopup(page)
        self.popup.owner = self
        self.popup.picked.connect(self._picked)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(350)
        self._timer.timeout.connect(self.run)
        self._token = 0
        self.edit.textChanged.connect(self._typed)
        self.edit.returnPressed.connect(self.run)
        self.edit.installEventFilter(self)
        page.installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self.edit and event.type() == QEvent.KeyPress and event.key() == Qt.Key_Escape:
            self.popup.hide()
            return True
        if obj is self.edit and event.type() == QEvent.FocusIn and self.edit.text().strip():
            if self.popup.scroll.widget() is not None:
                self._place()
                self.popup.show()
                self.popup.raise_()
        if obj is self._page and event.type() in (QEvent.Resize, QEvent.Move):
            if self.popup.isVisible():
                self._place()
        return super().eventFilter(obj, event)

    def _typed(self, text: str) -> None:
        # Tables filter as you type; the chat search runs on Enter only.
        self._token += 1
        self._timer.stop()
        self.popup.hide()
        self.filter_changed.emit(text.strip())

    def _place(self) -> None:
        at = self.mapTo(self._page, QPoint(self.width() - self.popup.width(), self.height() + 4))
        self.popup.move(max(8, at.x()), at.y())

    def run(self) -> None:
        q = self.edit.text().strip()
        if len(q) < 2:
            return
        from tahmeed.ui.async_utils import schedule_coro

        self._timer.stop()
        self._token += 1
        self._place()
        self.popup.show_text("Searching…")
        schedule_coro(self._search(q, self._token))

    async def _search(self, q: str, token: int) -> None:
        try:
            res = await proof_service.search(q)
        except Exception as exc:  # noqa: BLE001
            if token == self._token:
                self.popup.show_text(f"Search failed: {exc}")
            return
        if token != self._token:
            return
        self.show_results(res)

    def show_results(self, res: dict[str, Any]) -> int:
        self._place()
        return self.popup.show_results(res)

    def _picked(self, kind: str, hit: dict[str, Any]) -> None:
        self.popup.hide()
        self.picked.emit(kind, hit)


__all__ = ["SearchBox", "SearchPopup"]
