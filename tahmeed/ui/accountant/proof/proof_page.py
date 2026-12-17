"""Payment Proof page (accountant desk) — the canvas "Main" screen.

Day entries of a 1–4 day range against the payments confirmed in the
WhatsApp group, with KPIs and a detail drawer. Four tabs: Matched
(one line per day entry beside its transaction), Unlinked chat, Unlinked
entries and All transactions (with the balance against the day entries).
Highlight lines, then right-click (or Ctrl+L) to link, unlink or mark them.
"Open full context" swaps the page for the full context view, with ← Back (D10).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from PySide6.QtCore import QDate, QModelIndex, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDateEdit,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from tahmeed.services import proof_service
from tahmeed.ui.accountant.proof import style as S
from tahmeed.ui.accountant.proof.actions import (
    MONEY_IN_KINDS,
    clear_payment_status,
    link_context,
    mark_money_in,
    mark_outside,
    open_link_dialog,
    quick_link,
    unlink_with_reason,
)
from tahmeed.ui.accountant.proof.events import proof_events
from tahmeed.ui.widgets.excel_column_filter import (
    SORT_DESC,
    ExcelFilterHeaderView,
    cascade_column_values,
)

_THUMB_CACHE: dict[str, QPixmap] = {}
_THUMB_CACHE_MAX = 200
# While the server scans an upload's files: check every few seconds, then
# re-match once when the last file is done (about 15 minutes at most).
SCAN_POLL_MS = 4000
SCAN_POLL_LIMIT = 225
_IMAGE_TYPES = ("image/",)


def fmt_range(start: date, end: date) -> str:
    """Short range for the header: "17 Dec 2026", "15 → 17 Dec 2026", "30 Nov → 2 Dec 2026"."""
    if start == end:
        return f"{start.day} {start:%b %Y}"
    if start.year != end.year:
        return f"{start.day} {start:%b %Y} → {end.day} {end:%b %Y}"
    if start.month != end.month:
        return f"{start.day} {start:%b} → {end.day} {end:%b %Y}"
    return f"{start.day} → {end.day} {end:%b %Y}"


def short_ref(ref: str) -> str:
    return ref if len(ref) <= 11 else f"{ref[:7]}…{ref[-3:]}"


def sentence(text: str) -> str:
    t = (text or "").strip()
    return t[:1].upper() + t[1:].lower() if t else ""


def _local_stamp(value: Any) -> str:
    """``16 Dec 11:20`` from an ISO timestamp (shown in local time)."""
    if not value:
        return ""
    try:
        ts = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)
    if ts.tzinfo is not None:
        ts = ts.astimezone()
    return f"{ts.day} {ts:%b %H:%M}"


# ─────────────────────────────────────────────────────────────── small widgets


class RangeDialog(QDialog):
    """From / To, at most four days (D: Range ≤ 4 days)."""

    def __init__(self, start: date, end: date, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("WhatsApp export dates")
        self.setModal(True)
        self.setStyleSheet(f"QDialog {{ background:#fff; }} QLabel {{ font:12px {S.FONT}; color:{S.TEXT_3}; }}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        row = QHBoxLayout()
        self.start = self._date(start)
        self.end = self._date(end)
        row.addWidget(S.label("From", color=S.TEXT_3))
        row.addWidget(self.start)
        row.addWidget(S.label("To", color=S.TEXT_3))
        row.addWidget(self.end)
        lay.addLayout(row)
        self._note = S.label("", color="#9B1C1C")
        lay.addWidget(self._note)
        btns = QHBoxLayout()
        btns.addStretch()
        cancel = S.ghost_button("Cancel")
        ok = S.primary_button("Show")
        cancel.clicked.connect(self.reject)
        ok.clicked.connect(self._accept)
        btns.addWidget(cancel)
        btns.addWidget(ok)
        lay.addLayout(btns)
        self.start.dateChanged.connect(self._keep_order)

    @staticmethod
    def _date(d: date) -> QDateEdit:
        e = QDateEdit(QDate(d.year, d.month, d.day))
        e.setCalendarPopup(True)
        e.setDisplayFormat("d MMM yyyy")
        e.setFixedWidth(130)
        e.setFocusPolicy(Qt.ClickFocus)  # no highlighted day part when the page opens
        arrow = S.icon_file("mdi.calendar-month-outline", S.TEXT_3, 16)
        arrow_off = S.icon_file("mdi.calendar-month-outline", "#C4C9D1", 16)
        e.setStyleSheet(
            f"QDateEdit {{ font:13px {S.FONT}; padding:0 8px; border:1px solid {S.INPUT_BORDER};"
            f" border-radius:6px; color:{S.TEXT}; background:#fff;"
            f" selection-background-color:#DBEAFE; selection-color:{S.TEXT}; }}"
            f"QDateEdit:hover {{ border-color:{S.PRIMARY}; }}"
            "QDateEdit::drop-down { subcontrol-origin:padding; subcontrol-position:center right;"
            " width:26px; border:none; }"
            + (f"QDateEdit::down-arrow {{ image:url({arrow}); width:16px; height:16px; }}" if arrow else "")
            + (f"QDateEdit::down-arrow:disabled {{ image:url({arrow_off}); }}" if arrow_off else "")
            + f"QDateEdit:disabled {{ background:#F3F4F6; color:#9CA3AF; border-color:{S.BORDER}; }}"
        )
        return e

    def _keep_order(self) -> None:
        if self.end.date() < self.start.date():
            self.end.setDate(self.start.date())

    def values(self) -> tuple[date, date]:
        return self.start.date().toPython(), self.end.date().toPython()

    def _accept(self) -> None:
        a, b = self.values()
        if b < a:
            self._note.setText("To is before From.")
            return
        if (b - a).days + 1 > proof_service.MAX_RANGE_DAYS:
            self._note.setText(f"At most {proof_service.MAX_RANGE_DAYS} days.")
            return
        self.accept()


class Kpi(QFrame):
    def __init__(self, caption: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("kpi")
        self._border(S.BORDER)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(1)
        lay.addWidget(S.label(caption, size=11, color=S.MUTED))
        self.value = S.label("—", size=19, weight=700)
        lay.addWidget(self.value)
        self.sub = S.label("", size=11, color=S.MUTED)
        lay.addWidget(self.sub)
        self.bar_track = QFrame()
        self.bar_track.setFixedHeight(5)
        self.bar_track.setStyleSheet("background:#E5E7EB; border-radius:2px; border:none;")
        self.bar = QFrame(self.bar_track)
        self.bar.setFixedHeight(5)
        self.bar.setStyleSheet(f"background:{S.GREEN}; border-radius:2px; border:none;")
        self.bar_track.hide()
        lay.addSpacing(3)
        lay.addWidget(self.bar_track)
        self._ratio = 0.0

    def _border(self, color: str) -> None:
        self.setStyleSheet(f"QFrame#kpi {{ background:#fff; border:1px solid {color}; border-radius:8px; }}")

    def set(self, value: str, sub: str = "", *, color: str = S.TEXT, border: str = S.BORDER) -> None:
        self.value.setText(value)
        self.value.setStyleSheet(f"color:{color}; font:700 19px {S.FONT}; background:transparent; border:none;")
        self.sub.setText(sub)
        self.sub.setVisible(bool(sub) or not self.bar_track.isVisible())
        self._border(border)

    def set_bar(self, ratio: float | None) -> None:
        self.bar_track.setVisible(ratio is not None)
        self.sub.setVisible(ratio is None)
        self._ratio = max(0.0, min(1.0, ratio or 0.0))
        self._resize_bar()

    def _resize_bar(self) -> None:
        self.bar.setFixedWidth(int(self.bar_track.width() * self._ratio))

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._resize_bar()


class PillButton(QPushButton):
    """A clickable chip (filters, checks)."""

    def __init__(self, text: str, css: str, active_css: str | None = None) -> None:
        super().__init__(text)
        self._css = css
        self._active_css = active_css or css
        self.setCursor(Qt.PointingHandCursor)
        self.setCheckable(True)
        self.toggled.connect(self._paint)
        self._paint(False)

    def _paint(self, on: bool) -> None:
        self.setStyleSheet(self._active_css if on else self._css)


def filter_pill(text: str) -> PillButton:
    base = "QPushButton {{ background:{bg}; color:{fg}; border:none; border-radius:9px; padding:2px 8px; font:600 11px 'Segoe UI'; }}"
    grey = S.TONES["grey"]
    dark = S.TONES["dark"]
    return PillButton(text, base.format(bg=grey[0], fg=grey[1]), base.format(bg=dark[0], fg=dark[1]))


class TotalsFooter(QWidget):
    """TOTAL line under a table (as Browse → Simple): bold amounts with a
    double underline, each under its own column, for the rows shown."""

    HEIGHT = 32

    def __init__(self, table: QTableWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._t = table
        self._label = ""
        self._cells: dict[int, str] = {}
        self.setFixedHeight(self.HEIGHT)
        self.setObjectName("totalsFooter")
        table.horizontalHeader().sectionResized.connect(lambda *_: self.update())
        table.horizontalScrollBar().valueChanged.connect(lambda *_: self.update())

    def set_totals(self, label: str, cells: dict[int, str]) -> None:
        self._label, self._cells = label, dict(cells)
        self.setToolTip(label)
        self.update()

    def text_for(self, col: int) -> str:
        return self._cells.get(col, "")

    @property
    def label(self) -> str:
        return self._label

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#F1F5F9"))
        p.setPen(QPen(QColor(S.BORDER), 1))
        p.drawLine(0, 0, self.width(), 0)
        hdr = self._t.horizontalHeader()
        x0 = self._t.viewport().geometry().x()
        font = QFont(S.FONT.split(",")[0].strip("'\" "), 9)
        font.setBold(True)
        p.setFont(font)
        fm = p.fontMetrics()
        first_money = min(self._cells) if self._cells else self._t.columnCount()
        label_w = sum(hdr.sectionSize(c) for c in range(first_money)) - 12
        p.setPen(QColor(S.TEXT))
        p.drawText(x0 + 10 - hdr.offset(), 0, max(label_w, 60), self.HEIGHT, Qt.AlignLeft | Qt.AlignVCenter,
                   fm.elidedText(self._label, Qt.ElideRight, max(label_w, 60)))
        for col, text in self._cells.items():
            if hdr.isSectionHidden(col):
                continue
            left = x0 + hdr.sectionViewportPosition(col)
            w = hdr.sectionSize(col)
            rect_w = w - 12
            p.setPen(QColor(S.TEXT))
            p.drawText(left + 6, 0, rect_w, self.HEIGHT - 4, Qt.AlignRight | Qt.AlignVCenter, text)
            tw = min(fm.horizontalAdvance(text), rect_w)
            y = (self.HEIGHT - 4 + fm.height()) // 2 + 1
            p.setPen(QPen(QColor(S.TEXT), 1))
            p.drawLine(left + 6 + rect_w - tw, y, left + 6 + rect_w, y)
            p.drawLine(left + 6 + rect_w - tw, y + 2, left + 6 + rect_w, y + 2)
        p.end()


def footer_totals(key: str, shown: list[dict[str, Any]], total_lines: int,
                  pays_by_ref: dict[str, dict[str, Any]]) -> tuple[str, dict[str, float]]:
    """TOTAL label and the sums (by column header) of the rows shown in tab ``key``.

    A payment that covers several entries repeats on each line of Matched:
    Paid and Mresho count every payment once."""
    n = len(shown)
    noun = "payment" if TAB_KIND[key] == "pay" else "line"
    label = f"TOTAL · {n:,} {noun}{'' if n == 1 else 's'}"
    if n != total_lines:
        label = f"TOTAL · {n:,} of {total_lines:,} {noun}s shown"
    sums: dict[str, float] = {}
    if TAB_KIND[key] == "pay":
        unique = {p["ref"]: p for p in shown if p.get("ref")}
        sums["TZS"] = sum(float(p.get("amount") or 0) for p in unique.values())
        sums["Mresho"] = sum(float(p.get("fee") or 0) for p in unique.values())
        return label, sums
    backs = [r for r in shown if r.get("_money")]
    if backs and key != "money":
        pays = [r for r in shown if not r.get("_money")]
        paid = sum(float(r.get("amount") or 0) for r in pays)
        added = sum(float(r.get("amount") or 0) for r in backs)
        sums["TZS"] = paid - added  # payments less add-backs = the sheet's SUM
        label += f" · {len(pays):,} payments {S.money(paid)} − {len(backs):,} add-backs {S.money(added)}"
        return label, sums
    sums["TZS"] = sum(float(r.get("amount") or 0) for r in shown)
    if key == "matched":
        refs = {ref for r in shown for ref in r.get("payment_refs") or []}
        pays = [pays_by_ref[r] for r in refs if r in pays_by_ref]
        sums["Paid"] = sum(float(p.get("amount") or 0) for p in pays)
        sums["Mresho"] = sum(float(p.get("fee") or 0) for p in pays)
    return label, sums


class PercentTable(QTableWidget):
    """Columns sized to their content; the flex column takes what is left.

    Every column gets the width its header and cells need (capped, so one long
    name cannot take the table). The flex column (description / paid to) fills
    the rest; when space runs out it shrinks to its minimum first, then the
    other columns give way in proportion down to theirs. ``percents`` only
    size an empty table.
    """

    CAP = 280       # the most a non-flex column takes for its content
    PAD = 18        # cell padding
    HEADER_PAD = 30  # header padding + the filter arrow
    CHIP_PAD = 26   # the pill drawn around chip text
    SAMPLE = 1500   # rows measured (enough for a day or a week)

    def __init__(self, headers: list[str], percents: list[float], minimums: list[int],
                 flex: int, parent: QWidget | None = None, *, chip_col: int | None = None) -> None:
        super().__init__(0, len(headers), parent)
        self._percents = percents
        self._minimums = minimums
        self._flex = flex  # the column that gives way (description / paid to)
        self._chip_col = chip_col
        self._natural: list[int] | None = None
        self._fit_due = False
        self.setHorizontalHeaderLabels(headers)
        S.style_table(self)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.horizontalHeader().setStretchLastSection(True)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        m = self.model()
        for sig in (m.dataChanged, m.rowsInserted, m.rowsRemoved, m.modelReset):
            sig.connect(self._content_changed)

    def _content_changed(self, *_a) -> None:
        self._natural = None
        if not self._fit_due:
            self._fit_due = True
            QTimer.singleShot(0, self, self.fit)

    def natural_widths(self) -> list[int]:
        """Width each column needs: header text and the widest cell (capped)."""
        if self._natural is not None:
            return self._natural
        fm = self.fontMetrics()
        hfm = self.horizontalHeader().fontMetrics()
        out = []
        for c in range(self.columnCount()):
            h = self.horizontalHeaderItem(c)
            w = hfm.horizontalAdvance(h.text() if h else "") + self.HEADER_PAD
            pad = self.PAD + (self.CHIP_PAD if c == self._chip_col else 0)
            for r in range(min(self.rowCount(), self.SAMPLE)):
                it = self.item(r, c)
                if it is not None and it.text():
                    w = max(w, fm.horizontalAdvance(it.text()) + pad)
            out.append(max(self._minimums[c], w if c == self._flex else min(w, self.CAP)))
        self._natural = out
        return out

    def fit(self) -> None:
        self._fit_due = False
        w = self.viewport().width()
        if w <= 0:
            return
        if self.rowCount() == 0:
            widths = [max(m, int(w * p / 100)) for p, m in zip(self._percents, self._minimums)]
        else:
            widths = list(self.natural_widths())
        f = self._flex
        others = sum(widths) - widths[f]
        widths[f] = w - others  # the flex column fills (or gives back) the rest
        if widths[f] < self._minimums[f]:
            widths[f] = self._minimums[f]
            need = others + widths[f] - w  # still too wide: the rest give way in proportion
            slack = {c: widths[c] - self._minimums[c] for c in range(len(widths))
                     if c != f and widths[c] > self._minimums[c]}
            total = sum(slack.values())
            if total > 0:
                for c, room in slack.items():
                    widths[c] -= min(room, int(round(need * room / total)))
        for i, cw in enumerate(widths[:-1]):
            self.setColumnWidth(i, cw)

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self.fit()


def _item(text: str, *, right: bool = False, tone: str | None = None, key: str | None = None,
          enabled: bool = True) -> QTableWidgetItem:
    it = QTableWidgetItem(text)
    it.setTextAlignment((Qt.AlignRight if right else Qt.AlignLeft) | Qt.AlignVCenter)
    if tone:
        it.setData(S.ROLE_TONE, tone)
    if key is not None:
        it.setData(S.ROLE_KEY, key)
    if not enabled:
        it.setFlags(Qt.ItemIsSelectable)
    return it


def _short_day(day: str) -> str:
    try:
        d = date.fromisoformat(day)
    except (TypeError, ValueError):
        return day or ""
    return f"{d.day} {d:%b}"


def _desc_item(ln: dict[str, Any]) -> QTableWidgetItem:
    """Description cell; a back-dated row (own date not its reconciled day) says so."""
    text = ln.get("description") or ""
    shown, tips = text, [text]
    dated = ln.get("day") or ""
    main = ln.get("_main_day") or ln.get("sheet")  # the sheet's usual date (see annotate_lines)
    if dated and main and dated != main:
        shown += f"  (dated {_short_day(dated)})"
        tips.append(f"Back-dated: dated {dated}, on the {_short_day(ln.get('sheet') or '')} reconciled sheet")
    if is_unsaved(ln) and ln.get("_mark_unsaved", True):
        shown += "  · not saved"
        tips.append("Not saved in the register yet (this PC's draft): matched, but save the register"
                    " to link or mark it by hand")
    it = _item(shown)
    it.setToolTip("\n".join(tips))
    return it


def annotate_lines(lines: list[dict[str, Any]]) -> None:
    """Mark what is worth showing on each line.

    Back-dated = dated other than the date most lines of its sheet carry (a
    sheet filed under the 16th whose lines are dated the 15th is not
    back-dated; its 8th and 9th lines are). "Not saved" only when the
    sheet mixes saved and unsaved lines (else the page chip says it)."""
    from collections import Counter

    by_sheet: dict[str, Counter] = {}
    for ln in lines:
        by_sheet.setdefault(ln.get("sheet") or "", Counter())[ln.get("day") or ""] += 1
    main = {s: min(c, key=lambda d: (-c[d], d)) for s, c in by_sheet.items() if c}
    unsaved = [is_unsaved(ln) for ln in lines]
    mixed = any(unsaved) and not all(unsaved)
    for ln in lines:
        ln["_main_day"] = main.get(ln.get("sheet") or "") or ln.get("sheet")
        ln["_mark_unsaved"] = mixed


def is_unsaved(line: dict[str, Any]) -> bool:
    """A register row from this PC's unsaved draft (not in the register yet)."""
    return any(str(i).startswith("unsaved:") for i in (line.get("ids") or [line.get("id") or ""]))


class Thumb(QLabel):
    clicked = Signal(str)

    def __init__(self, sha: str = "", text: str = "", *, size: int = 64, active: bool = False) -> None:
        super().__init__(text)
        self._sha = sha
        self.setFixedSize(size, size)
        self.setAlignment(Qt.AlignCenter)
        self.setWordWrap(True)
        border = f"2px solid {S.PRIMARY}" if active else f"1px solid {S.BORDER}"
        self.setStyleSheet(
            f"background:#F3F4F6; border:{border}; border-radius:6px; color:{S.TEXT_3};"
            f" font:10px {S.FONT};"
        )
        if sha:
            self.setCursor(Qt.PointingHandCursor)

    def mousePressEvent(self, e) -> None:  # noqa: N802
        if self._sha:
            self.clicked.emit(self._sha)
            e.accept()  # not also a click on what holds it (a quote)
            return
        super().mousePressEvent(e)


def cover_pixmap(data: bytes, w: int, h: int) -> QPixmap | None:
    pm = QPixmap()
    if not pm.loadFromData(data):
        return None
    pm = pm.scaled(w, h, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    x = max(0, (pm.width() - w) // 2)
    y = max(0, (pm.height() - h) // 2)
    return pm.copy(x, y, w, h)


async def thumbnail(sha: str, content_type: str, size: int = 64) -> QPixmap | None:
    key = f"{sha}:{size}"
    if key in _THUMB_CACHE:
        return _THUMB_CACHE[key]
    if not (content_type or "").startswith(_IMAGE_TYPES):
        return None
    data, _headers = await proof_service.get_file_bytes(sha)
    pm = cover_pixmap(data, size, size)
    if pm is not None:
        if len(_THUMB_CACHE) >= _THUMB_CACHE_MAX:
            _THUMB_CACHE.pop(next(iter(_THUMB_CACHE)))
        _THUMB_CACHE[key] = pm
    return pm


def open_proof_file(parent: QWidget, sha: str, name: str = "") -> None:
    from tahmeed.ui.widgets.receipt_file_viewer import open_receipt_viewer

    open_receipt_viewer(parent, sha, title_hint=name or "Chat file", loader=proof_service.load_for_viewer,
                        open_other_externally=True)  # Excel, Word, … open in their own app


# ─────────────────────────────────────────────────────────────── tabs

TABS = (
    ("matched", "Matched"),
    ("chat", "Unlinked chat"),
    ("entries", "Unlinked entries"),
    ("entries_all", "All entries"),
    ("all", "All transactions"),
    ("money", "Money in"),
)
TAB_KIND = {"matched": "row", "chat": "pay", "entries": "row", "entries_all": "row", "all": "pay",
            "money": "money"}
_PAY_HEADERS = ["S/N", "Time", "Sender", "Transaction ID", "Paid to", "Nature", "TZS", "Mresho", "Link"]
_PAY_SPEC = (_PAY_HEADERS, [5, 7, 13, 15, 17, 10, 11, 8, 14], [40, 50, 70, 100, 80, 64, 76, 56, 80], 4, 8)
# headers, column percents, minimum widths, the column that gives way, the chip column
TABLE_SPECS: dict[str, tuple[list[str], list[float], list[int], int, int]] = {
    "matched": (["S/N", "Truck", "Description", "TZS", "Transaction ID", "Paid", "Mresho", "Link"],
                [5, 11, 21, 11, 17, 11, 9, 15], [40, 76, 90, 76, 100, 76, 60, 90], 2, 7),
    "chat": _PAY_SPEC,
    "entries": (["S/N", "Truck", "Description", "App by", "TZS", "Status"],
                [5, 13, 37, 17, 13, 15], [40, 76, 90, 70, 76, 90], 2, 5),
    "entries_all": (["S/N", "Truck", "Description", "App by", "TZS", "Transaction ID", "Link"],
                    [5, 11, 29, 15, 11, 15, 14], [40, 76, 90, 70, 76, 100, 90], 2, 6),
    "all": _PAY_SPEC,
    # Positive lines of the sheet: deposits, refunds, deductions (not chat payments).
    "money": (["S/N", "Truck", "Description", "App by", "TZS", "Kind"],
              [5, 12, 38, 15, 13, 17], [40, 76, 90, 70, 76, 100], 2, 5),
}


NUMBER_HEADERS = {"S/N", "TZS", "Paid", "Mresho"}
# The amount behind each tab's lines (for "Showing N of M · total").
AMOUNT_KEY = "amount"


def _number(text: str) -> float | None:
    try:
        return float(text.replace(",", "").strip())
    except ValueError:
        return None


def _norm(text: str) -> str:
    """Lower case without spaces or commas: "T211 ELV" / "300,000" match "t211" / "300000"."""
    return "".join(ch for ch in str(text).lower() if not ch.isspace() and ch != ",")


# Line fields searched besides the cells (full refs, phones, control numbers).
_SEARCH_FIELDS = ("ref", "payment_refs", "payee", "phone", "acct", "control_no", "description",
                  "truck", "channel", "posted_by", "note", "approver")


def sn(row: dict[str, Any], index: int) -> str:
    """S/N of a day entry: its register serial (as in the Table), else its position."""
    serial = row.get("serial")
    return str(serial) if serial not in (None, "") else str(index + 1)


def _add_back_label(ln: dict[str, Any]) -> str:
    """Every positive line is an add-back; a deposit / refund / deduct says which."""
    kind = ln.get("kind") or "unknown"
    if kind == "unknown":
        return "Add-back"
    return f"Add-back · {ln.get('kind_label') or kind}" + (" (marked)" if ln.get("marked") else "")


def _add_back_tip(ln: dict[str, Any]) -> str:
    tip = "Money in on the sheet: netted off in the sheet total, never a chat payment."
    if ln.get("marked"):
        tip += f"\nMarked by {ln.get('marked_by') or 'desk'}" + (f": {ln['note']}" if ln.get("note") else "")
    elif (ln.get("kind") or "unknown") != "unknown":
        tip += "\nKind read from the description."
    return tip + "\nOptional: right-click to say deposit, refund or deduct."


def is_add_back(line: dict[str, Any]) -> bool:
    """A money-in line (deposit / refund / deduct): adds back to the sheet."""
    return bool(line.get("_money"))


def is_matched(row: dict[str, Any]) -> bool:
    """A day entry with a chat payment behind it (not "paid outside group")."""
    return bool(row.get("payment_refs")) and row.get("status") != "outside"


class TabStrip(QFrame):
    """The Proof tabs (same track as the Table | Proof switch), each with a count."""

    changed = Signal(str)

    def __init__(self, tabs: tuple[tuple[str, str], ...], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("proofTabs")
        self.setStyleSheet(f"QFrame#proofTabs {{ background:{S.SEG_BG}; border-radius:8px; }}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self._names = dict(tabs)
        self.buttons: dict[str, QPushButton] = {}
        for key, name in tabs:
            b = QPushButton(name)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self.set_current(k))
            lay.addWidget(b)
            self.buttons[key] = b
        self.current = tabs[0][0]
        self._paint()

    def set_count(self, key: str, n: int) -> None:
        self.buttons[key].setText(f"{self._names[key]}  {n}")

    def set_current(self, key: str, *, emit: bool = True) -> None:
        self.current = key
        self._paint()
        if emit:
            self.changed.emit(key)

    def _paint(self) -> None:
        on = (f"QPushButton {{ background:#fff; color:{S.TEXT}; border:none; border-radius:6px;"
              f" padding:5px 12px; font:600 12px {S.FONT}; }}")
        off = (f"QPushButton {{ background:transparent; color:{S.TEXT_2}; border:none;"
               f" border-radius:6px; padding:5px 12px; font:12px {S.FONT}; }}")
        for k, b in self.buttons.items():
            b.setStyleSheet(on if k == self.current else off)


# ─────────────────────────────────────────────────────────────── drawer


class Drawer(QFrame):
    """The detail pane of the selected row or payment (canvas: aside)."""

    open_context = Signal()
    change_requested = Signal()
    unlink_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("proofDrawer")
        self.setStyleSheet(
            f"QFrame#proofDrawer {{ background:#fff; border:1px solid {S.BORDER}; border-radius:8px; }}"
        )
        self.setMaximumWidth(360)
        self.setMinimumWidth(280)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea { background:transparent; border:none; }")
        body = QWidget()
        body.setStyleSheet("background:transparent;")
        self._body = QVBoxLayout(body)
        self._body.setContentsMargins(0, 0, 0, 0)
        self._body.setSpacing(10)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        btns = QHBoxLayout()
        btns.setSpacing(6)
        self.context_btn = S.primary_button("Full context", size=12, pad="7px 10px")
        self.context_btn.setToolTip("Open the full context: the chat around this entry or payment")
        self.context_btn.clicked.connect(self.open_context)
        self.change_btn = S.ghost_button("Change link", size=12, pad="7px 10px")
        self.change_btn.clicked.connect(self.change_requested)
        self.unlink_btn = S.danger_button("Unlink")
        self.unlink_btn.clicked.connect(self.unlink_requested)
        for b in (self.context_btn, self.change_btn, self.unlink_btn):
            b.setMinimumWidth(b.sizeHint().width())  # never clipped in a narrow drawer
        btns.addWidget(self.context_btn)
        btns.addWidget(self.change_btn)
        btns.addWidget(self.unlink_btn)
        btns.addStretch()
        outer.addLayout(btns)
        self._token = 0
        self.show_empty()

    def _clear(self) -> None:
        while self._body.count():
            it = self._body.takeAt(0)
            w = it.widget()
            if w is not None:
                S.drop(w)
            elif it.layout() is not None:
                lay = it.layout()
                while lay.count():
                    sub = lay.takeAt(0).widget()
                    if sub is not None:
                        S.drop(sub)

    def show_empty(self, text: str = "Select a day entry or a chat transaction.") -> None:
        self._token += 1
        self._clear()
        self._body.addWidget(S.label(text, color=S.MUTED, wrap=True))
        self._body.addStretch()
        self.context_btn.setEnabled(False)
        self.set_actions()

    def set_actions(self, *, change: str | None = None, unlink: str | None = None) -> None:
        """Enable Change link / Unlink; the texts may change ("Link…", "Clear status")."""
        self.change_btn.setText(change or "Change link")
        self.change_btn.setEnabled(change is not None)
        self.unlink_btn.setText(unlink or "Unlink")
        self.unlink_btn.setEnabled(unlink is not None)

    def show_item(
        self,
        *,
        title: str,
        status: tuple[str, str],
        explain: str,
        bills: list[dict[str, Any]],
        payments: list[dict[str, Any]],
        warnings: list[str],
        message_ids: list[str],
        can_open: bool,
    ) -> None:
        self._token += 1
        token = self._token
        self._clear()
        head = QHBoxLayout()
        head.setSpacing(8)
        t = S.label(title, size=14, weight=700, wrap=True)
        head.addWidget(t, 1)
        head.addWidget(S.chip(status[0], status[1]), 0, Qt.AlignTop)
        self._body.addLayout(head)
        if explain:
            ex = S.label(explain, color=S.TEXT_3, wrap=True)
            ex.setTextFormat(Qt.RichText)
            self._body.addWidget(ex)
        for b in bills[:2]:
            self._body.addWidget(self._box(
                f"Bill · {b.get('requester') or ''} · {b.get('time') or ''}",
                (b.get("text") or "").strip(), bg=S.HEAD_BG, border=S.BORDER, head_color=S.MUTED,
            ))
        for p in payments[:3]:
            self._body.addWidget(self._box(self.pay_head(p), self.pay_body(p), bg="#EEF7F1",
                                           border="#CFE9D8", head_color="#14632F", rich=True))
        if len(payments) > 3:
            self._body.addWidget(S.label(f"+ {len(payments) - 3} more payments", size=11, color=S.MUTED))
        for w in warnings[:4]:
            warn = S.label(w, color="#8A4B08", wrap=True)
            warn.setStyleSheet(
                f"color:#8A4B08; background:#FEF6E7; border:none; border-radius:6px; padding:6px 8px; font:12px {S.FONT};"
            )
            self._body.addWidget(warn)
        self._files = QHBoxLayout()
        self._files.setSpacing(6)
        self._files.addWidget(Thumb(text="…"))
        self._files.addStretch()
        self._body.addLayout(self._files)
        self._body.addStretch()
        self.context_btn.setEnabled(can_open)
        from tahmeed.ui.async_utils import schedule_coro

        schedule_coro(self._load_files(token, message_ids))

    @staticmethod
    def pay_head(p: dict[str, Any]) -> str:
        reply = " (reply)" if p.get("bill_link") == "reply-quote" else ""
        return f"Payment · {p.get('posted_by') or ''} · {p.get('time') or ''}{reply}"

    @staticmethod
    def pay_body(p: dict[str, Any]) -> str:
        parts = [f"{p.get('ref')} · TZS <b>{S.money(p.get('amount'))}</b> to {p.get('payee') or '—'}"]
        if p.get("channel"):
            ch = str(p["channel"])
            parts.append(f"{ch} ({p['phone']})" if p.get("phone") else ch)
        if p.get("selcom_seq"):
            of = f" of {p['selcom_seq_of']}" if p.get("selcom_seq_of") else ""
            parts.append(f"Txn {p['selcom_seq']}{of}")
        return " · ".join(parts)

    @staticmethod
    def _box(head: str, body: str, *, bg: str, border: str, head_color: str, rich: bool = False) -> QFrame:
        f = QFrame()
        f.setObjectName("dbox")
        f.setStyleSheet(f"QFrame#dbox {{ background:{bg}; border:1px solid {border}; border-radius:8px; }}")
        lay = QVBoxLayout(f)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(3)
        lay.addWidget(S.label(head, size=11, color=head_color, wrap=True))
        b = S.label(body, wrap=True)
        b.setTextFormat(Qt.RichText if rich else Qt.PlainText)
        b.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(b)
        return f

    async def _load_files(self, token: int, message_ids: list[str]) -> None:
        files: dict[str, dict[str, Any]] = {}
        missing: list[str] = []  # named in the chat, not in the phone export
        for mid in [m for m in message_ids if m][:6]:
            try:
                ctx = await proof_service.get_context(mid, around=0)
            except Exception:  # noqa: BLE001 — the drawer still shows the rest
                continue
            for m in ctx.get("messages") or []:
                if m.get("id") != mid:
                    continue
                quote = m.get("quote") or {}
                # the file a reply answers (also through the bill it replied to)
                for f in list(m.get("files") or []) + list(quote.get("files") or []):
                    files.setdefault(f["sha256"], f)
                stored = {f.get("name") for f in quote.get("files") or []}
                missing += [n for n in quote.get("file_names") or [] if n not in stored and n not in missing]
        if token != self._token:
            return
        while self._files.count():
            w = self._files.takeAt(0).widget()
            if w is not None:
                S.drop(w)
        for name in missing[:3]:
            th = Thumb(text=f"{name.replace('_', '_​')[:22]}\nnot in export")
            th.setFixedWidth(120)
            th.setToolTip(f"{name}\nNamed in the chat, but the file was not in the uploaded export.\n"
                          "Upload a phone export (with media) that covers this day to keep it.")
            self._files.addWidget(th)
        if not files and not missing:
            self._files.addWidget(Thumb(text="no files"))
        for f in list(files.values())[:5]:
            name = f.get("name") or ""
            th = Thumb(f["sha256"], name.replace("_", "_​")[:24] if not str(f.get("content_type") or "").startswith("image/") else "")
            th.setToolTip(name)
            th.clicked.connect(lambda sha, n=name: open_proof_file(self, sha, n))
            self._files.addWidget(th)
            if f.get("stored"):
                try:
                    pm = await thumbnail(f["sha256"], f.get("content_type") or "")
                except Exception:  # noqa: BLE001
                    pm = None
                if token != self._token:
                    return
                if pm is not None:
                    th.setPixmap(pm)
        self._files.addStretch()


# ─────────────────────────────────────────────────────────────── the page


class ProofMain(QWidget):
    """Everything on the canvas "Main" screen."""

    context_requested = Signal(object, object)  # row doc | None, payment doc | None
    search_picked = Signal(str, object)  # kind, hit (Phase 6 search)
    high_checks_changed = Signal(int)
    range_changed = Signal(object, object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet(f"background:{S.PAGE_BG};")
        today = date.today()
        self._start = today
        self._end = today
        # Reconciled (register) day compared with the export: its rows, whatever
        # their own dates (back-dated lines too). Follows the export's first
        # day until the user picks one.
        self._sheet = today
        self._sheet_chosen = False
        self._report_id: str | None = None
        self._analysis: dict[str, Any] | None = None
        self._selected_row: dict[str, Any] | None = None
        self._selected_pay: dict[str, Any] | None = None
        self._load_token = 0
        self.range_chosen = False
        self._search_text = ""  # the search box filters every table
        # The day "Clear & start again" goes back to (the dashboard sets the register's day).
        self.default_day = date.today
        self._scan_chip: QLabel | None = None
        self._scan_polls = 0
        self._build()

    # ── build

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)

        # header
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(S.label("Proof", size=20, weight=700))
        head.addSpacing(8)
        head.addWidget(S.label("Reconciled", color=S.TEXT_3))
        self.sheet_edit = RangeDialog._date(self._sheet)
        self.sheet_edit.setFixedHeight(S.HEAD_H)
        self.sheet_edit.setToolTip("The register day to prove: every row on that day's sheet,"
                                   " back-dated ones included")
        self.sheet_edit.dateChanged.connect(self._on_sheet_picked)
        head.addWidget(self.sheet_edit)
        head.addSpacing(8)
        head.addWidget(S.label("WhatsApp export", color=S.TEXT_3))
        self.range_btn = QPushButton()
        self.range_btn.setCursor(Qt.PointingHandCursor)
        self.range_btn.setFixedHeight(S.HEAD_H)
        self.range_btn.setStyleSheet(
            f"QPushButton {{ text-align:left; font:13px {S.FONT}; padding:0 10px;"
            f" border:1px solid {S.INPUT_BORDER}; border-radius:6px; color:{S.TEXT}; background:#fff; }}"
            "QPushButton:hover { background:#F9FAFB; }"
        )
        S.with_icon(self.range_btn, "mdi.calendar-range", S.TEXT_3)
        self.range_btn.setToolTip("The days of chat (WhatsApp export) compared with the reconciled day"
                                  " · at most 4 days")
        self.range_btn.clicked.connect(self._pick_range)
        head.addWidget(self.range_btn)
        head.addSpacing(12)
        from tahmeed.ui.accountant.proof.search_box import SearchBox

        self.search = SearchBox(self)
        self.search.picked.connect(self.search_picked)
        self.search.filter_changed.connect(self.set_search)
        head.addWidget(self.search, 1)
        head.addSpacing(4)
        pad = "0 12px"
        self.upload_btn = S.with_icon(S.primary_button("Upload exports", pad=pad), "mdi.cloud-upload-outline", "#FFFFFF")
        self.upload_btn.setToolTip("Upload the WhatsApp export(s) and, if you have it, the MATUMIZI report Excel")
        self.upload_btn.clicked.connect(self._upload)
        self.rematch_btn = S.with_icon(S.ghost_button("Re-match", pad=pad), "mdi.refresh", S.PRIMARY)
        self.rematch_btn.setToolTip("Reload and match the register against the chat again")
        self.rematch_btn.clicked.connect(lambda: self.refresh(fresh=True))
        self.pack_btn = S.with_icon(S.ghost_button("Proof pack", pad=pad), "mdi.file-pdf-box", S.RED)
        self.pack_btn.setToolTip("Download the proof pack PDF: totals, checks, each linked pair with pictures")
        self.pack_btn.clicked.connect(self._pack)
        self.reset_btn = S.with_icon(S.ghost_button("Clear && start again", pad=pad), "mdi.restart", S.TEXT_2)
        self.reset_btn.setToolTip("Back to the register's day; clears column filters, selection and"
                                  " the Excel choice. Nothing is deleted; re-uploading never duplicates.")
        self.reset_btn.clicked.connect(self.start_again)
        for b in (self.upload_btn, self.rematch_btn, self.pack_btn, self.reset_btn):
            b.setFixedHeight(S.HEAD_H)
            head.addWidget(b)
        root.addLayout(head)

        # sources
        self.sources = QHBoxLayout()
        self.sources.setSpacing(8)
        root.addLayout(self.sources)

        # KPIs
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setContentsMargins(0, 0, 0, 0)
        self.k_register = Kpi("Register total")
        self.k_chat = Kpi("Chat paid")
        self.k_diff = Kpi("Difference")
        self.k_charges = Kpi("Charges")
        self.k_cover = Kpi("Proof coverage")
        self.k_open = Kpi("Not linked")
        for i, k in enumerate((self.k_register, self.k_chat, self.k_diff, self.k_charges, self.k_cover, self.k_open)):
            grid.addWidget(k, 0, i)
            grid.setColumnStretch(i, 1)
        root.addLayout(grid)


        # workspace: one tab per view, the drawer beside them
        work = QHBoxLayout()
        work.setSpacing(12)
        card = S.card()
        cl = QVBoxLayout(card)
        cl.setContentsMargins(1, 1, 1, 1)
        cl.setSpacing(0)
        top = QWidget()
        top.setObjectName("paneTop")
        top.setStyleSheet(f"QWidget#paneTop {{ background:transparent; border-bottom:1px solid {S.BORDER}; }}")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(10, 8, 12, 8)
        tl.setSpacing(8)
        self.tabs = TabStrip(TABS)
        self.tabs.changed.connect(self._on_tab)
        tl.addWidget(self.tabs)
        tl.addStretch()
        self.filter_note = S.label("", size=11, color=S.TEXT_2)
        self.filter_note.setTextFormat(Qt.RichText)
        tl.addWidget(self.filter_note)
        self.clear_filters_btn = S.ghost_button("Clear filters", size=11, pad="3px 8px")
        self.clear_filters_btn.clicked.connect(lambda: self.clear_filters(self.tabs.current))
        tl.addWidget(self.clear_filters_btn)
        self.hint = S.label("▾ on a column filters · highlight, then right-click for actions",
                            size=11, color=S.MUTED)
        tl.addWidget(self.hint)
        cl.addWidget(top)
        self.views = QStackedWidget()
        cl.addWidget(self.views, 1)

        self._tables: dict[str, PercentTable] = {}
        self._footers: dict[str, TotalsFooter] = {}
        self._lines: dict[str, list[dict[str, Any]]] = {k: [] for k, _ in TABS}
        for key, _name in TABS:
            headers, percents, minimums, flex, chip_col = TABLE_SPECS[key]
            t = PercentTable(headers, percents, minimums, flex, chip_col=chip_col)
            t.setMinimumHeight(220)
            t.setSelectionMode(QTableWidget.ExtendedSelection)
            t.setItemDelegateForColumn(chip_col, S.ChipDelegate(t))
            t.setContextMenuPolicy(Qt.CustomContextMenu)
            t.customContextMenuRequested.connect(lambda pos, k=key: self._show_menu(k, pos))
            t.itemSelectionChanged.connect(lambda k=key: self._on_selection(k))
            self._install_filters(key, t, headers, chip_col)
            self._tables[key] = t
            page = QWidget()
            pl = QVBoxLayout(page)
            pl.setContentsMargins(0, 0, 0, 0)
            pl.setSpacing(0)
            pl.addWidget(t, 1)
            footer = TotalsFooter(t)
            self._footers[key] = footer
            pl.addWidget(footer)
            if key == "all":
                pl.addWidget(self._balance_bar())
            elif key == "entries_all":
                pl.addWidget(self._entries_bar())
            self.views.addWidget(page)
        self.matched = self._tables["matched"]
        self.chat = self._tables["chat"]
        self.entries = self._tables["entries"]
        self.entries_all = self._tables["entries_all"]
        self.all_tx = self._tables["all"]
        work.addWidget(card, 1)

        self.drawer = Drawer()
        self.drawer.open_context.connect(self._open_context)
        self.drawer.change_requested.connect(self._change_link)
        self.drawer.unlink_requested.connect(self._unlink)
        work.addWidget(self.drawer, 0)
        root.addLayout(work, 1)

        QShortcut(QKeySequence("Ctrl+L"), self, activated=self._link_selected)
        QShortcut(QKeySequence.SelectAll, self, activated=lambda: self._tables[self.tabs.current].selectAll())
        self._show_filter_note()
        proof_events.changed.connect(self._on_changed)
        self.range_btn.setText(fmt_range(self._start, self._end))

    def _entries_bar(self) -> QFrame:
        """All entries: their total, and how much of it has a payment behind it."""
        bar = QFrame()
        bar.setObjectName("entBar")
        bar.setStyleSheet(
            f"QFrame#entBar {{ background:{S.HEAD_BG}; border:none; border-top:1px solid {S.BORDER};"
            " border-bottom-left-radius:8px; border-bottom-right-radius:8px; }")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(12, 9, 12, 9)
        self.ent_text = QLabel()
        self.ent_text.setTextFormat(Qt.RichText)
        self.ent_text.setStyleSheet(f"color:{S.TEXT_2}; font:12px {S.FONT}; background:transparent; border:none;")
        bl.addWidget(self.ent_text, 1)
        return bar

    def _balance_bar(self) -> QFrame:
        """All transactions: their total beside the day entries total."""
        bar = QFrame()
        bar.setObjectName("balBar")
        bar.setStyleSheet(
            f"QFrame#balBar {{ background:{S.HEAD_BG}; border:none; border-top:1px solid {S.BORDER};"
            " border-bottom-left-radius:8px; border-bottom-right-radius:8px; }")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(12, 9, 12, 9)
        bl.setSpacing(10)
        self.bal_text = QLabel()
        self.bal_text.setTextFormat(Qt.RichText)
        self.bal_text.setStyleSheet(f"color:{S.TEXT_2}; font:12px {S.FONT}; background:transparent; border:none;")
        bl.addWidget(self.bal_text, 1)
        self.bal_chip = S.chip("—", "grey")
        bl.addWidget(self.bal_chip)
        return bar

    # ── range / loading

    def current_range(self) -> tuple[date, date]:
        return self._start, self._end

    def set_range(self, start: date, end: date | None = None, *, load: bool = True) -> None:
        end = end or start
        self.range_chosen = True  # kept when the user leaves the page and comes back
        if (start, end) != (self._start, self._end):
            self._report_id = None
        self._start, self._end = start, end
        self.range_btn.setText(fmt_range(start, end))
        if not self._sheet_chosen:
            self._show_sheet(start)
        if load:
            self.refresh()

    def current_sheet(self) -> date:
        return self._sheet

    def set_sheet(self, day: date, *, load: bool = True) -> None:
        """Pick the reconciled day (the export range stays as it is)."""
        self._sheet_chosen = True
        self._show_sheet(day)
        if load:
            self.refresh()

    def _show_sheet(self, day: date) -> None:
        self._sheet = day
        self.sheet_edit.blockSignals(True)
        self.sheet_edit.setDate(QDate(day.year, day.month, day.day))
        self.sheet_edit.blockSignals(False)

    def _link_sheet(self) -> date | None:
        """Reconciled day for the link dialog: none when a report decides it."""
        return None if self._report_id else self._sheet

    def _sync_sheet_picker(self) -> None:
        """Off while a report Excel is compared: the report's own sheet day(s) count."""
        on = self._report_id is None
        self.sheet_edit.setEnabled(on)
        self.sheet_edit.setToolTip(
            "The register day to prove: every row on that day's sheet, back-dated ones included" if on
            else "A report Excel is compared: its own sheet day(s) are used (back-dated lines included)."
                 " “Clear & start again” goes back to the register.")

    def _on_sheet_picked(self, qd: QDate) -> None:
        day = date(qd.year(), qd.month(), qd.day())
        if day != self._sheet:
            self.set_sheet(day)

    def start_again(self) -> None:
        """Reset the view only (nothing is deleted): the default day, no
        column filters, no selection, no Excel picked (a report kept for that
        day is still used when the register has no rows)."""
        self.search.edit.clear()
        for key, _name in TABS:
            t = self._tables[key]
            t.horizontalHeader().clear_filters()
            t.clearSelection()
        self._report_id = None
        self._sheet_chosen = False
        self._sync_sheet_picker()
        self.tabs.set_current("matched", emit=False)
        self.views.setCurrentIndex(0)
        self.drawer.show_empty()
        day = self.default_day() or date.today()
        self.set_range(day)
        self.range_changed.emit(day, day)

    def _pick_range(self) -> None:
        dlg = RangeDialog(self._start, self._end, self)
        if dlg.exec() == QDialog.Accepted:
            a, b = dlg.values()
            self.set_range(a, b)
            self.range_changed.emit(a, b)

    def refresh(self, *, fresh: bool = False) -> None:
        from tahmeed.ui.async_utils import schedule_coro

        schedule_coro(self._load(fresh=fresh))

    async def _load(self, *, fresh: bool = False) -> None:
        self._load_token += 1
        token = self._load_token
        start, end, report_id, sheet = self._start, self._end, self._report_id, self._sheet
        self._set_sources_text("Loading…")
        self.rematch_btn.setEnabled(False)
        try:
            # A report decides its own reconciled day(s): no picker day then.
            # Table mode also counts this PC's unsaved register rows of the day.
            unsaved = [] if report_id else await self._unsaved_rows(sheet)
            analysis = await proof_service.get_analysis(start, end, report_id=report_id, fresh=fresh,
                                                        sheet=None if report_id else sheet,
                                                        unsaved=unsaved or None)
            if report_id is None and not int((analysis.get("totals") or {}).get("register_rows") or 0):
                report_id = await self._kept_report(start, end)
                if report_id:
                    analysis = await proof_service.get_analysis(start, end, report_id=report_id,
                                                                fresh=fresh)
            batches = await proof_service.list_batches(start, end)
            details = []
            for b in batches[:4]:
                try:
                    details.append(await proof_service.get_batch(b["_id"]))
                except Exception:  # noqa: BLE001 — scan progress is optional
                    details.append(b)
        except Exception as exc:  # noqa: BLE001
            if token == self._load_token:
                self.rematch_btn.setEnabled(True)
                self._set_sources_text(f"Could not load proof: {exc}", color="#9B1C1C")
            return
        if token != self._load_token:
            return
        self.rematch_btn.setEnabled(True)
        self._report_id = report_id
        self._sync_sheet_picker()
        self.apply(analysis, details)
        self._watch_scan(details, token)

    @staticmethod
    async def _unsaved_rows(sheet: date) -> list[dict[str, Any]]:
        """Register rows of the reconciled day typed or imported here but not saved."""
        import asyncio as aio

        from tahmeed.services.proof_drafts import unsaved_rows

        try:
            return await aio.to_thread(unsaved_rows, sheet)
        except Exception:  # noqa: BLE001 — saved rows still load
            return []

    @staticmethod
    async def _kept_report(start: date, end: date) -> str | None:
        """The newest report Excel kept for these days (the register has none):
        one covering the whole range first, else any that overlaps it."""
        try:
            reports = await proof_service.list_reports(start, end)
        except Exception:  # noqa: BLE001 — the register view still loads
            return None
        a, b = start.isoformat(), end.isoformat()
        whole = [r for r in reports if r.get("range_from", "") <= a and r.get("range_to", "") >= b]
        pick = (whole or reports or [None])[0]
        return str(pick["_id"]) if pick else None

    # ── background scan

    def _watch_scan(self, batches: list[dict[str, Any]], token: int) -> None:
        """Files still being scanned on the server: follow them, then re-match."""
        ids = [b["_id"] for b in batches
               if int((b.get("scan_progress") or {}).get("pending") or 0)
               and (b.get("scanner") or {}).get("available", True)]
        if not ids:
            return
        self._scan_polls = 0
        self._next_scan_poll(token, ids)

    def _next_scan_poll(self, token: int, ids: list[str]) -> None:
        from tahmeed.ui.async_utils import schedule_coro

        QTimer.singleShot(SCAN_POLL_MS, self, lambda: schedule_coro(self._poll_scan(token, ids)))

    async def _poll_scan(self, token: int, ids: list[str]) -> None:
        if token != self._load_token:
            return  # range changed or the page reloaded (which follows on its own)
        try:
            progs = [(await proof_service.get_batch(i)).get("scan_progress") or {} for i in ids]
        except Exception:  # noqa: BLE001 — Re-match still works by hand
            return
        if token != self._load_token:
            return
        if sum(int(p.get("pending") or 0) for p in progs) == 0:
            proof_service.invalidate(self._start, self._end)
            self.refresh(fresh=True)
            return
        self._set_scan_chip(progs)
        self._scan_polls += 1
        if self._scan_polls < SCAN_POLL_LIMIT:
            self._next_scan_poll(token, ids)

    def _set_scan_chip(self, prog: list[dict[str, Any]]) -> None:
        chip = self._scan_chip
        if chip is None:
            return
        total = sum(int(p.get("total") or 0) for p in prog)
        scanned = sum(int(p.get("scanned") or 0) for p in prog)
        matched = sum(int(p.get("matched") or 0) for p in prog)
        pending = sum(int(p.get("pending") or 0) for p in prog)
        text = f"Scanned {scanned}/{total} · {matched} matched by control no. / amount / truck"
        if pending:
            text += " · scanning…"
        try:
            chip.setText(text)
        except RuntimeError:  # chip replaced by a reload
            self._scan_chip = None

    def apply(self, analysis: dict[str, Any], batches: list[dict[str, Any]] | None = None) -> None:
        """Fill the page from an analysis (also used by tests with a fake one)."""
        self._analysis = analysis
        self._rows_by_id = {r["id"]: r for r in analysis.get("rows") or []}
        self._pays_by_ref = {p["ref"]: p for p in analysis.get("payments") or []}
        self._bills_by_id = {b["id"]: b for b in analysis.get("bills") or []}
        self._links_by_id = {lk["id"]: lk for lk in analysis.get("links") or []}
        self._fill_sources(batches or [])
        self._fill_kpis(analysis.get("totals") or {})
        self._fill_tables()
        self.drawer.show_empty()
        high = int((analysis.get("check_counts") or {}).get("by_severity", {}).get("high", 0) or 0)
        self.high_checks_changed.emit(high)

    # ── sources

    def _clear_layout(self, lay) -> None:
        while lay.count():
            it = lay.takeAt(0)
            if it.widget() is not None:
                S.drop(it.widget())

    def _set_sources_text(self, text: str, color: str = S.MUTED) -> None:
        self._clear_layout(self.sources)
        self.sources.addWidget(S.label(text, color=color))
        self.sources.addStretch()

    def _empty_sheet_note(self) -> str:
        """Why table mode found nothing: no register rows on the reconciled day."""
        a = self._analysis or {}
        t = a.get("totals") or {}
        if self._report_id or a.get("register_source") == "report" or not a:
            return ""
        if int(t.get("register_rows") or 0) or int(t.get("money_in_rows") or 0):
            return ""
        day = a.get("sheet_from") or self._sheet.isoformat()
        try:
            shown = f"{date.fromisoformat(day):%d %b %Y}".lstrip("0")
        except ValueError:
            shown = day
        return (f"No register rows on the {shown} sheet — import that day's MATUMIZI into the register,"
                " pick another Reconciled date, or upload it as a report Excel")

    def _fill_sources(self, batches: list[dict[str, Any]]) -> None:
        self._clear_layout(self.sources)
        self._scan_chip = None
        n_unsaved = int((self._analysis or {}).get("unsaved_rows") or 0)
        if n_unsaved and not self._report_id:
            chip = S.chip(f"Includes {n_unsaved} unsaved register row{'s' if n_unsaved != 1 else ''}"
                          " from this PC", "amber")
            chip.setToolTip("Rows typed or imported in the Daily Register but not saved yet. They are"
                            " matched with the chat; save the register to link or mark them by hand"
                            " and to make them visible on other PCs.")
            self.sources.addWidget(chip)
        note = self._empty_sheet_note()
        if note:
            warn = S.chip("⚠ " + note, "amber")
            warn.setToolTip("Table mode compares the chat with rows entered in the app for the Reconciled day."
                            " That day has none, so nothing can be linked.")
            self.sources.addWidget(warn)
        if not batches:
            if note or n_unsaved:
                self.sources.addStretch()
            return
        web = next((s for b in batches for s in b.get("sources") or [] if s.get("kind") == "web"), None)
        phone = next((s for b in batches for s in b.get("sources") or [] if s.get("kind") != "web"), None)
        if web:
            name = "chat.md" if str(web.get("filename", "")).lower().endswith((".md", ".zip")) else web.get("filename")
            self.sources.addWidget(S.chip(
                f"Web export · {name} · {web.get('messages', 0)} msgs · {web.get('replies', 0)} reply links", "green"))
        if phone:
            kept = sum(int((b.get("stats") or {}).get("files_stored", 0) or 0) for b in batches
                       if any(s.get("kind") != "web" for s in b.get("sources") or []))
            self.sources.addWidget(S.chip(f"Phone export · zip · {kept} files kept", "green"))
        prog = [b.get("scan_progress") for b in batches if b.get("scan_progress")]
        if prog:
            total = sum(p.get("total", 0) for p in prog)
            needs = sum(p.get("needs_you", 0) for p in prog)
            if total:
                c = S.chip("", "blue")
                self._scan_chip = c
                self._set_scan_chip(prog)
                if needs:
                    c.setToolTip(f"{needs} file(s) unclear or unreadable — left for you to check")
                self.sources.addWidget(c)
        if self._analysis and self._analysis.get("register_source") == "report":
            self.sources.addWidget(S.chip("Compared against report Excel", "indigo"))
        latest = batches[0]
        self.sources.addWidget(S.label(
            f"Uploaded by {latest.get('uploaded_by_name') or '—'} · {_local_stamp(latest.get('uploaded_at'))}"
            f" · parser v{latest.get('parser_version', '?')}", color=S.MUTED))
        self.sources.addStretch()

    # ── KPIs

    def _fill_kpis(self, t: dict[str, Any]) -> None:
        # Headline = the sheet's own total (Excel SUM of every line): payments
        # out less add-backs (money in). The payments alone are matched with the chat.
        paid = float(t.get("register_total") or 0)
        n_in = int(t.get("money_in_rows") or 0)
        net = abs(float(t["register_net"])) if t.get("register_net") is not None else paid
        sub = f"{t.get('register_rows', 0)} payments entered"
        if n_in:
            sub = (f"{t.get('register_rows', 0)} payments {S.money(paid)}"
                   f" − {n_in} add-back{'s' if n_in != 1 else ''} {S.money(t.get('money_in_total'))}")
        self.k_register.set(S.money(net), sub)
        self.k_register.setToolTip(self._money_in_tip(t))
        self.k_chat.set(S.money(t.get("chat_paid")), f"{t.get('confirmations', 0)} confirmations")
        diff = t.get("difference")
        off = diff is not None and abs(float(diff)) >= 0.5
        self.k_diff.set(S.money(diff), "payments out − chat paid",
                        color=S.RED if off else S.TEXT, border="#F3C7C7" if off else S.BORDER)
        self.k_charges.set(S.money(t.get("charges")),
                           f"fees {S.money(t.get('fees'))} · cash-out {S.money(t.get('cash_out'))}")
        cov = t.get("coverage")
        self.k_cover.set("—" if cov is None else f"{round(float(cov) * 100)}%", color=S.GREEN)
        self.k_cover.set_bar(None if cov is None else float(cov))
        n_rows = int(t.get("rows_not_linked") or 0)
        self.k_open.set(f"{n_rows} row{'' if n_rows == 1 else 's'} · {t.get('payments_not_linked', 0)} pay",
                        f"{S.money(t.get('unexplained'))} unexplained")

    @staticmethod
    def _money_in_tip(t: dict[str, Any]) -> str:
        """Register KPI tooltip: payments, money in by kind, and the sheet's net."""
        by = t.get("money_in_by_kind") or {}
        parts = ["Register total = the sheet's total (as Excel's SUM of every line):",
                 f"Payments out: {S.money(t.get('register_total'))} ({t.get('register_rows', 0)} rows)"]
        for kind, label in (("deposit", "Deposits"), ("refund", "Refunds"), ("deduct", "Deducts"),
                            ("unknown", "Other add-backs")):
            if float(by.get(kind) or 0):
                parts.append(f"{label}: +{S.money(by[kind])}")
        if int(t.get("money_in_rows") or 0):
            parts.append(f"Sheet total: {S.money(abs(float(t.get('register_net') or 0)))}")
            parts.append("Chat payments are compared with the payments out (Difference card).")
        return "\n".join(parts)

    # ── checks (shown as warnings in the drawer)

    def checks_for(self, row_ids: set[str], refs: set[str]) -> list[dict[str, Any]]:
        out = []
        for c in (self._analysis or {}).get("checks") or []:
            if row_ids & set(c.get("row_ids") or []) or refs & set(c.get("payment_refs") or []):
                out.append(c)
        order = {"high": 0, "medium": 1, "review": 2}
        return sorted(out, key=lambda c: order.get(c.get("severity"), 3))

    # ── tabs

    def _on_tab(self, key: str) -> None:
        self.views.setCurrentIndex([k for k, _ in TABS].index(key))
        self._on_selection(key)
        self._show_filter_note()

    # ── column filters (Excel-style ▾ on every header)

    def _install_filters(self, key: str, t: QTableWidget, headers: list[str], chip_col: int) -> None:
        kinds = {i: "number" if h in NUMBER_HEADERS else "text" for i, h in enumerate(headers)}
        hdr = ExcelFilterHeaderView(t, filterable_columns=set(range(len(headers))), sort_kinds=kinds)
        t.setHorizontalHeader(hdr)
        hdr.setSectionResizeMode(QHeaderView.Fixed)
        hdr.setStretchLastSection(True)
        hdr.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hdr.setHighlightSections(False)
        hdr.setFixedHeight(S.HEADER_HEIGHT)
        hdr.set_label_provider(lambda c, h=headers: h[c])
        hdr.set_value_provider(lambda c, k=key: self._filter_values(k, c))
        hdr.filter_changed.connect(lambda _c, _v, k=key: self._apply_filters(k))
        hdr.sort_requested.connect(lambda c, mode, k=key: self.sort_by(k, c, mode))
        t.setProperty("chip_col", chip_col)

    def _cell(self, t: QTableWidget, row: int, col: int) -> str:
        it = t.item(row, col)
        text = it.text() if it is not None else ""
        if col == t.property("chip_col"):
            text = text.split(" · ")[0]  # "Group · 33 of 48" filters as "Group"
        return text.strip() or "(blank)"

    def _filter_values(self, key: str, col: int) -> set[str]:
        t = self._tables[key]
        rows = [{c: self._cell(t, i, c) for c in range(t.columnCount())} for i in range(t.rowCount())]
        return cascade_column_values(rows, target_col=col, active_filters=t.horizontalHeader().active_filters())

    def set_search(self, text: str) -> None:
        """The search box: keep the lines holding ``text`` in every tab."""
        self._search_text = _norm(text)
        for key, _name in TABS:
            self._apply_filters(key)
        self._show_filter_note()

    def _haystack(self, key: str, t: QTableWidget, row: int) -> str:
        parts = [t.item(row, c).text() for c in range(t.columnCount()) if t.item(row, c) is not None]
        lines = self._lines.get(key) or []
        if row < len(lines):
            ln = lines[row]
            for f in _SEARCH_FIELDS:
                v = ln.get(f)
                parts.extend(v if isinstance(v, list) else [v] if v else [])
        return _norm(" ".join(str(p) for p in parts))

    def _apply_filters(self, key: str) -> None:
        t = self._tables[key]
        active = t.horizontalHeader().active_filters()
        q = self._search_text
        t.setUpdatesEnabled(False)
        for i in range(t.rowCount()):
            hide = any(self._cell(t, i, c) not in ok for c, ok in active.items())
            if not hide and q:
                hide = q not in self._haystack(key, t, i)
            t.setRowHidden(i, hide)
        t.setUpdatesEnabled(True)
        if hasattr(self, "tabs"):
            # filtered: the tab shows how many lines are left
            n = len(self.shown_lines(key)) if (active or q) else len(self._lines.get(key) or [])
            self.tabs.set_count(key, n)
        if key == self.tabs.current:
            self._on_selection(key)
            self._show_filter_note()
        self._update_footer(key)

    def _update_footer(self, key: str) -> None:
        """TOTAL line of ``key``: the money of the rows shown (filters included)."""
        footer = self._footers.get(key) if hasattr(self, "_footers") else None
        if footer is None:
            return
        label, sums = footer_totals(key, self.shown_lines(key), len(self._lines.get(key) or []),
                                    getattr(self, "_pays_by_ref", {}) or {})
        headers = TABLE_SPECS[key][0]
        sign = "+" if key == "money" else ""
        cells = {headers.index(h): sign + S.money(v) for h, v in sums.items() if h in headers}
        if key == "money" and self._lines.get(key):
            label += " · add-backs (netted off in the sheet total)"
        footer.set_totals(label, cells)

    def clear_filters(self, key: str) -> None:
        """Clear the column filters of ``key`` and the search text (all tabs)."""
        t = self._tables[key]
        t.horizontalHeader().clear_filters()
        if self._search_text:
            self.search.edit.clear()  # set_search("") re-applies every tab
        self._apply_filters(key)

    def shown_lines(self, key: str) -> list[dict[str, Any]]:
        t, lines = self._tables[key], self._lines.get(key) or []
        return [ln for i, ln in enumerate(lines) if i < t.rowCount() and not t.isRowHidden(i)]

    def _show_filter_note(self) -> None:
        key = self.tabs.current
        on = bool(self._tables[key].horizontalHeader().active_filters()) or bool(self._search_text)
        self.filter_note.setVisible(on)
        self.clear_filters_btn.setVisible(on)
        self.hint.setVisible(not on)
        if on:
            shown = self.shown_lines(key)
            total = sum(float(x.get(AMOUNT_KEY) or 0) for x in shown)
            self.filter_note.setText(
                f"Showing <b>{len(shown)}</b> of {len(self._lines.get(key) or [])}"
                f" · <b>{S.money(total)}</b>")

    def sort_by(self, key: str, col: int, mode: str) -> None:
        """Header ▾ sort: reorder the tab's lines and fill it again (filters kept)."""
        t = self._tables[key]
        lines = self._lines.get(key) or []
        numeric = t.horizontalHeaderItem(col).text() in NUMBER_HEADERS

        def sort_key(i: int):
            text = self._cell(t, i, col)
            n = _number(text) if numeric else None
            return (n is None, n if n is not None else 0.0, text.lower())

        order = sorted(range(min(len(lines), t.rowCount())), key=sort_key, reverse=mode == SORT_DESC)
        self._lines[key] = [lines[i] for i in order]
        self._fill_one(key)
        self._apply_filters(key)

    def _fill_one(self, key: str) -> None:
        if key == "matched":
            self._fill_matched()
        elif key == "entries":
            self._fill_entries()
        elif key == "entries_all":
            self._fill_all_entries()
        elif key == "money":
            self._fill_money()
        elif key == "chat":
            self._fill_pays(self.chat, self._lines["chat"], status_col=False)
        else:
            self._fill_pays(self.all_tx, self._lines["all"], status_col=True)

    def current_tab(self) -> str:
        return self.tabs.current

    def _fill_tables(self) -> None:
        a = self._analysis or {}
        rows = list(a.get("rows") or [])
        pays = sorted(a.get("payments") or [], key=lambda p: (p.get("day") or "", p.get("time") or ""))
        lines = [{**r, "ids": [r["id"]], "count": 1} for r in rows]
        money = [{**m, "ids": [m["id"]], "count": 1, "_money": True} for m in a.get("money_in") or []]
        annotate_lines(lines + money)
        self._lines = {
            "matched": [ln for ln in lines if is_matched(ln)],
            "chat": [p for p in pays if p.get("status") != "linked"],
            "entries": [ln for ln in lines if not is_matched(ln)],
            # Every line of the sheet, add-backs included: totals like the Excel SUM.
            "entries_all": sorted(lines + money, key=lambda x: (x.get("sheet") or "", x.get("serial") or 0)),
            "all": pays,
            "money": money,
        }
        self._fill_matched()
        self._fill_entries()
        self._fill_all_entries()
        self._fill_pays(self.chat, self._lines["chat"], status_col=False)
        self._fill_pays(self.all_tx, self._lines["all"], status_col=True)
        self._fill_money()
        for key, _name in TABS:
            self.tabs.set_count(key, len(self._lines[key]))
            self._apply_filters(key)  # column filters stay on across reloads
        self._show_filter_note()
        self._fill_balance((a.get("totals") or {}))
        self._selected_row = None
        self._selected_pay = None

    @staticmethod
    def _begin(t: QTableWidget, n: int) -> None:
        t.blockSignals(True)
        t.setUpdatesEnabled(False)
        t.clearContents()
        t.setRowCount(n)

    @staticmethod
    def _end_fill(t: QTableWidget) -> None:
        t.setUpdatesEnabled(True)
        t.blockSignals(False)

    def _when(self, p: dict[str, Any]) -> str:
        when = p.get("time") or ""
        if self._start != self._end and p.get("day"):
            when = f"{int(p['day'][8:10])} {when}"
        return when

    def _fill_matched(self) -> None:
        """One line per day entry; a payment covering several entries repeats on each."""
        t, lines = self.matched, self._lines["matched"]
        self._begin(t, len(lines))
        for i, ln in enumerate(lines):
            pays = [self._pays_by_ref[r] for r in ln.get("payment_refs") or [] if r in self._pays_by_ref]
            refs = list(ln.get("payment_refs") or [])
            t.setItem(i, 0, _item(sn(ln, i)))
            t.setItem(i, 1, _item(ln.get("truck") or "—", key=ln["id"]))
            desc = _desc_item(ln)
            t.setItem(i, 2, desc)
            t.setItem(i, 3, _item(S.money(ln.get("amount")), right=True))
            ref = _item(", ".join(short_ref(r) for r in refs))
            ref.setToolTip("\n".join(refs))
            t.setItem(i, 4, ref)
            t.setItem(i, 5, _item(S.money(sum(float(p.get("amount") or 0) for p in pays)), right=True))
            t.setItem(i, 6, _item(S.money(sum(float(p.get("fee") or 0) for p in pays)), right=True))
            st = ln.get("status") or "none"
            label = ln.get("status_label") or st
            if int(ln.get("group_size") or 0) > 1:
                label = f"{label} · {ln.get('group_index')} of {ln.get('group_size')}"
            t.setItem(i, 7, _item(label, tone=S.ROW_TONE.get(st, "grey")))
        self._end_fill(t)

    def _fill_entries(self) -> None:
        t, lines = self.entries, self._lines["entries"]
        self._begin(t, len(lines))
        for i, ln in enumerate(lines):
            t.setItem(i, 0, _item(sn(ln, i)))
            t.setItem(i, 1, _item(ln.get("truck") or "—", key=ln["id"]))
            desc = _desc_item(ln)
            t.setItem(i, 2, desc)
            t.setItem(i, 3, _item(ln.get("approver") or "—"))
            t.setItem(i, 4, _item(S.money(ln.get("amount")), right=True))
            st = ln.get("status") or "none"
            t.setItem(i, 5, _item(ln.get("status_label") or st, tone=S.ROW_TONE.get(st, "grey")))
        self._end_fill(t)

    def _fill_money(self) -> None:
        """Money in: positive lines (deposit / refund / deduct), as the sheet shows them."""
        t, lines = self._tables["money"], self._lines["money"]
        self._begin(t, len(lines))
        for i, ln in enumerate(lines):
            t.setItem(i, 0, _item(sn(ln, i)))
            t.setItem(i, 1, _item(ln.get("truck") or "—", key=ln["id"]))
            t.setItem(i, 2, _desc_item(ln))
            t.setItem(i, 3, _item(ln.get("approver") or "—"))
            t.setItem(i, 4, _item("+" + S.money(ln.get("amount")), right=True))
            chip = _item(_add_back_label(ln), tone=S.MONEY_TONE.get(ln.get("kind") or "unknown", "grey"))
            chip.setToolTip(_add_back_tip(ln))
            t.setItem(i, 5, chip)
        self._end_fill(t)

    def _fill_all_entries(self) -> None:
        """Every day entry, with its transaction (if any) and proof status."""
        t, lines = self.entries_all, self._lines["entries_all"]
        self._begin(t, len(lines))
        for i, ln in enumerate(lines):
            t.setItem(i, 0, _item(sn(ln, i)))
            t.setItem(i, 1, _item(ln.get("truck") or "—", key=ln["id"]))
            desc = _desc_item(ln)
            t.setItem(i, 2, desc)
            t.setItem(i, 3, _item(ln.get("approver") or "—"))
            if is_add_back(ln):
                t.setItem(i, 4, _item("+" + S.money(ln.get("amount")), right=True))
                t.setItem(i, 5, _item("—"))
                chip = _item(_add_back_label(ln), tone=S.MONEY_TONE.get(ln.get("kind") or "unknown", "grey"))
                chip.setToolTip(_add_back_tip(ln))
                t.setItem(i, 6, chip)
                continue
            t.setItem(i, 4, _item(S.money(ln.get("amount")), right=True))
            refs = list(ln.get("payment_refs") or []) if is_matched(ln) else []
            ref = _item(", ".join(short_ref(r) for r in refs) or "—")
            ref.setToolTip("\n".join(refs))
            t.setItem(i, 5, ref)
            st = ln.get("status") or "none"
            label = ln.get("status_label") or st
            if refs and int(ln.get("group_size") or 0) > 1:
                label = f"{label} · {ln.get('group_index')} of {ln.get('group_size')}"
            t.setItem(i, 6, _item(label, tone=S.ROW_TONE.get(st, "grey")))
        self._end_fill(t)
        pays = [ln for ln in lines if not is_add_back(ln)]
        backs = [ln for ln in lines if is_add_back(ln)]
        paid = sum(float(ln.get("amount") or 0) for ln in pays)
        added = sum(float(ln.get("amount") or 0) for ln in backs)
        linked = [ln for ln in pays if is_matched(ln)]
        open_ = [ln for ln in pays if not is_matched(ln)]
        head = (f"Sheet total <b style='color:{S.TEXT}'>{S.money(paid - added)}</b> · {len(lines)} lines"
                f" = {len(pays)} payments {S.money(paid)} − {len(backs)} add-backs {S.money(added)}"
                if backs else
                f"Day entries total <b style='color:{S.TEXT}'>{S.money(paid)}</b> · {len(pays)} rows")
        self.ent_text.setText(
            head
            + f" · with a transaction {S.money(sum(float(x.get('amount') or 0) for x in linked))} ({len(linked)})"
            + f" · without {S.money(sum(float(x.get('amount') or 0) for x in open_))} ({len(open_)})"
        )

    def _fill_pays(self, t: QTableWidget, pays: list[dict[str, Any]], *, status_col: bool) -> None:
        self._begin(t, len(pays))
        for i, p in enumerate(pays):
            t.setItem(i, 0, _item(str(i + 1)))
            t.setItem(i, 1, _item(self._when(p), key=p["ref"]))
            t.setItem(i, 2, _item(p.get("posted_by") or "—"))
            ref = _item(p["ref"])
            ref.setToolTip(p["ref"])
            t.setItem(i, 3, ref)
            payee = _item(p.get("payee") or "—")
            payee.setToolTip(p.get("payee") or "")
            t.setItem(i, 4, payee)
            t.setItem(i, 5, _item(p.get("channel") or "—"))
            t.setItem(i, 6, _item(S.money(p.get("amount")), right=True))
            t.setItem(i, 7, _item(S.money(p.get("fee") or 0), right=True))
            st = p.get("status")
            tone = S.PAY_TONE.get(st, "grey")
            if st == "linked" and int(p.get("row_count") or 0) > 1:
                tone = "blue"
            t.setItem(i, 8, _item(p.get("link_label") or "", tone=tone))
        self._end_fill(t)

    def _fill_balance(self, t: dict[str, Any]) -> None:
        paid = float(t.get("chat_paid") or 0)
        entries = float(t.get("register_total") or 0)
        diff = round(entries - paid, 2)
        left_out = int(t.get("payments_not_ours") or 0)
        note = f" <span style='color:{S.MUTED}'>({left_out} not ours left out)</span>" if left_out else ""
        self.bal_text.setText(
            f"Transactions total <b style='color:{S.TEXT}'>{S.money(paid)}</b>{note}"
            f" · Mresho {S.money(t.get('fees'))}"
            f" · Day entries total <b style='color:{S.TEXT}'>{S.money(entries)}</b>"
            f" · Difference <b style='color:{S.RED if abs(diff) >= 0.5 else S.TEXT}'>{S.money(diff)}</b>"
        )
        if abs(diff) < 0.5:
            S.set_chip(self.bal_chip, "Balanced", "green")
        else:
            S.set_chip(self.bal_chip, "Not balanced", "red")

    # ── selection / drawer

    def _selected_lines(self, key: str) -> list[dict[str, Any]]:
        t, lines = self._tables[key], self._lines.get(key) or []
        idx = sorted({i.row() for i in t.selectionModel().selectedRows()})
        # Rows hidden by a column filter never count (Ctrl+A selects them too).
        return [lines[i] for i in idx if 0 <= i < len(lines) and not t.isRowHidden(i)]

    def _on_selection(self, key: str) -> None:
        if key != self.tabs.current:
            return
        sel = self._selected_lines(key)
        self._selected_row = self._selected_pay = None
        if TAB_KIND[key] == "money" or (sel and is_add_back(sel[-1])):
            self.drawer.show_empty()
            return
        if TAB_KIND[key] == "row":
            self._selected_row = sel[-1] if sel else None
            if self._selected_row:
                self._show_row(self._selected_row)
        else:
            self._selected_pay = sel[-1] if sel else None
            if self._selected_pay:
                self._show_pay(self._selected_pay)
        if not self._selected_row and not self._selected_pay:
            self.drawer.show_empty()

    def _explain(self, why: list[str], link: dict[str, Any] | None, status: str) -> str:
        if status == "none":
            return "No payment in the chat matches this row."
        text = ("Linked by " + " + ".join(why) + ".") if why else ""
        if status == "waiting":
            text = "Bill found in the chat; no payment posted yet." + (f" ({' + '.join(why)})" if why else "")
        if link and abs(float(link.get("difference") or 0)) >= 0.5:
            reason = f" — {link['diff_reason']}" if link.get("diff_reason") else ""
            text += (f" Register {S.money(link.get('rows_total'))}, paid "
                     f"<b style='color:{S.TEXT}'>{S.money(link.get('paid_total'))}</b>{reason}.")
        return text

    def _show_row(self, line: dict[str, Any]) -> None:
        link = self._links_by_id.get(line.get("link_id") or "")
        refs = list(line.get("payment_refs") or [])
        pays = [self._pays_by_ref[r] for r in refs if r in self._pays_by_ref]
        bill = self._bills_by_id.get(line.get("bill_id") or "")
        desc = line.get("description") or ""
        title = f"{line['truck']} · {sentence(desc)}" if line.get("truck") else sentence(desc)
        st = line.get("status") or "none"
        warnings = [c.get("detail") or c.get("label") or "" for c in self.checks_for(set(line["ids"]), set(refs))]
        mids = ([bill["id"]] if bill else []) + [m for p in pays for m in (p.get("message_ids") or [])[:1]]
        self.drawer.show_item(
            title=title, status=(line.get("status_label") or st, S.ROW_TONE.get(st, "grey")),
            explain=self._explain(line.get("why") or [], link, st),
            bills=[bill] if bill else [], payments=pays, warnings=warnings, message_ids=mids,
            can_open=bool(pays or bill) or self._is_register_row(line),
        )
        if st == "outside":
            self.drawer.set_actions(unlink="Clear outside")
        elif refs:
            self.drawer.set_actions(change="Change link", unlink="Unlink")
        else:
            self.drawer.set_actions()  # right-click → Link to payment

    def _is_register_row(self, line: dict[str, Any]) -> bool:
        return (self._analysis or {}).get("register_source") == "register" and ":" not in str(line.get("id"))

    def _show_pay(self, p: dict[str, Any]) -> None:
        bill = self._bills_by_id.get(p.get("bill_id") or "")
        st = p.get("status")
        tone = S.PAY_TONE.get(st, "grey")
        if st == "linked" and int(p.get("row_count") or 0) > 1:
            tone = "blue"
        row_ids = {rid for lid in p.get("link_ids") or [] for rid in (self._links_by_id.get(lid) or {}).get("row_ids", [])}
        warnings = [c.get("detail") or c.get("label") or "" for c in self.checks_for(row_ids, {p["ref"]})]
        link = self._links_by_id.get((p.get("link_ids") or [""])[0])
        why = list(p.get("why") or []) or (link.get("why") if link else []) or []
        explain = self._explain(why, link, "linked") if st == "linked" else (
            "Internal transfer to a company wallet." if st == "internal"
            else "Marked not ours — left out of every total." if st == "not_ours"
            else "No register row matches this payment.")
        if p.get("note"):
            explain += f" Note: {p['note']}"
        mids = (p.get("message_ids") or [])[:1] + ([bill["id"]] if bill else [])
        self.drawer.show_item(
            title=f"{p['ref']} · {p.get('payee') or ''}", status=(p.get("link_label") or "", tone),
            explain=explain, bills=[bill] if bill else [], payments=[p], warnings=warnings,
            message_ids=mids, can_open=True,
        )
        if p.get("override") in ("internal", "not_ours"):
            self.drawer.set_actions(change="Change link", unlink="Clear status")
        elif st == "linked":
            self.drawer.set_actions(change="Change link", unlink="Unlink")
        else:
            self.drawer.set_actions(change="Link…")

    # ── right-click menu

    def _show_menu(self, key: str, pos) -> None:
        t = self._tables[key]
        idx = t.indexAt(pos)
        if not idx.isValid():
            return
        if not t.selectionModel().isRowSelected(idx.row(), QModelIndex()):
            t.clearSelection()
            t.selectRow(idx.row())
        menu = self.build_menu(key)
        if not menu.isEmpty():
            menu.exec(t.viewport().mapToGlobal(pos))

    def build_menu(self, key: str) -> QMenu:
        """The actions for what is highlighted in tab ``key``."""
        menu = QMenu(self)
        sel = self._selected_lines(key)
        if not sel:
            return menu
        if TAB_KIND[key] == "money" or all(is_add_back(x) for x in sel):
            self._money_menu(menu, sel)
        elif TAB_KIND[key] == "row" and any(is_add_back(x) for x in sel):
            menu.addAction("Add-backs are not chat payments: highlight only payment lines to link").setEnabled(False)
        elif TAB_KIND[key] == "row":
            self._row_menu(menu, sel)
        else:
            self._pay_menu(menu, sel)
        shown = len(self.shown_lines(key))
        if shown > len(sel):
            menu.addSeparator()
            menu.addAction(f"Select all shown ({shown})\tCtrl+A", self._tables[key].selectAll)
        return menu

    def _money_menu(self, menu: QMenu, lines: list[dict[str, Any]]) -> None:
        ids = [i for r in lines for i in r["ids"]]
        if any(is_unsaved(r) for r in lines):
            menu.addAction("Not saved yet — save the register to mark deposit / refund / deduct").setEnabled(False)
            return
        n = len(lines)
        total = sum(float(r.get("amount") or 0) for r in lines)
        head = menu.addAction(f"{n} money-in line{'s' if n != 1 else ''} · +{S.money(total)}")
        head.setEnabled(False)
        for kind, label in MONEY_IN_KINDS.items():
            act = menu.addAction(f"Mark as {label.lower()}",
                                 lambda k=kind: self._run(mark_money_in(self, ids, k)))
            act.setCheckable(True)
            act.setChecked(all(r.get("marked") and r.get("kind") == kind for r in lines))
        if any(r.get("marked") for r in lines):
            menu.addSeparator()
            menu.addAction("Clear mark (use the description's guess)",
                           lambda: self._run(mark_money_in(self, ids, "clear")))

    def _row_menu(self, menu: QMenu, rows: list[dict[str, Any]]) -> None:
        row_ids = [i for r in rows for i in r["ids"]]
        if any(is_unsaved(r) for r in rows):
            menu.addAction("Not saved yet — save the register to link or mark by hand").setEnabled(False)
            if len(rows) == 1:
                menu.addSeparator()
                menu.addAction("Open full context", self._open_context)
            return
        if all(r.get("status") == "outside" for r in rows):
            menu.addAction("Clear paid outside", lambda: self._run(mark_outside(self, row_ids, clear=True)))
        elif any(r.get("payment_refs") for r in rows):
            if len(rows) == 1:
                menu.addAction("Change link…", self._change_link)
                menu.addAction("Unlink…", self._unlink)
        else:
            want = sum(float(r.get("amount") or 0) for r in rows)
            n = len(rows)
            sub = menu.addMenu(f"Link {n} entr{'ies' if n != 1 else 'y'} ({S.money(want)}) to payment")
            picked = self.highlighted_payments()
            if picked:
                total = sum(float(p.get("amount") or 0) for p in picked)
                sub.addAction(f"The {len(picked)} highlighted payment{'s' if len(picked) != 1 else ''}"
                              f" · {S.money(total)}",
                              lambda: self._quick_link(row_ids, want, picked))
                sub.addSeparator()
            for p in self.payment_candidates(want):
                sub.addAction(f"{p.get('time') or ''} · {S.money(p.get('amount'))} · {p.get('payee') or '—'}"
                              f" · {short_ref(p['ref'])}",
                              lambda p=p: self._quick_link(row_ids, want, [p]))
            if sub.isEmpty():
                sub.addAction("No unlinked chat payments").setEnabled(False)
            menu.addAction("Mark paid outside group…", lambda: self._run(mark_outside(self, row_ids)))
        if len(rows) == 1:
            menu.addSeparator()
            menu.addAction("Open full context", self._open_context)

    def _pay_menu(self, menu: QMenu, pays: list[dict[str, Any]]) -> None:
        p = pays[-1]
        if all(x.get("override") in ("internal", "not_ours") for x in pays):
            menu.addAction("Clear status", lambda: self._run(clear_payment_status(self, [x["ref"] for x in pays])))
        elif len(pays) == 1 and p.get("status") == "linked":
            menu.addAction("Change link…", self._change_link)
            menu.addAction("Unlink…", self._unlink)
        else:
            paid = sum(float(x.get("amount") or 0) for x in pays)
            n = len(pays)
            sub = menu.addMenu(f"Link {n} payment{'s' if n != 1 else ''} ({S.money(paid)}) to entry")
            lines = self.highlighted_entries()
            if lines:
                ids = [i for r in lines for i in r["ids"]]
                total = sum(float(r.get("amount") or 0) for r in lines)
                sub.addAction(f"The {len(lines)} highlighted entr{'ies' if len(lines) != 1 else 'y'}"
                              f" · {S.money(total)}",
                              lambda: self._quick_link(ids, total, pays))
                sub.addSeparator()
            for r in self.row_candidates(paid):
                label = f"{sn(r, 0)} · {r.get('truck') or '—'} · {(r.get('description') or '')[:34]}" \
                        f" · {S.money(r.get('amount'))}"
                sub.addAction(label, lambda r=r: self._quick_link(list(r["ids"]), float(r.get("amount") or 0), pays))
            if sub.isEmpty():
                sub.addAction("No unlinked entries").setEnabled(False)
            ids = [i for r in lines for i in r["ids"]]
            menu.addAction("Choose entries…\tCtrl+L", lambda: self._link_payments(pays, ids))
        menu.addSeparator()
        if len(pays) == 1:
            menu.addAction("Open full context", self._open_context)
        menu.addAction("Copy transaction ID" if len(pays) == 1 else "Copy transaction IDs",
                       lambda: QApplication.clipboard().setText("\n".join(x["ref"] for x in pays)))

    def highlighted_payments(self) -> list[dict[str, Any]]:
        """Payments highlighted in Unlinked chat / All transactions, not linked yet."""
        out: dict[str, dict[str, Any]] = {}
        for key in ("chat", "all"):
            for p in self._selected_lines(key):
                if p.get("status") == "not_linked":
                    out.setdefault(p["ref"], p)
        return list(out.values())

    def highlighted_entries(self) -> list[dict[str, Any]]:
        """Entries highlighted in Unlinked entries / All entries, not linked yet."""
        out: dict[str, dict[str, Any]] = {}
        for key in ("entries", "entries_all"):
            for r in self._selected_lines(key):
                if not r.get("payment_refs") and r.get("status") != "outside" and not is_add_back(r):
                    out.setdefault(r["id"], r)
        return list(out.values())

    def row_candidates(self, amount: float, limit: int = 8) -> list[dict[str, Any]]:
        """Entries not linked yet, closest amount first."""
        rows = [r for r in self._lines.get("entries") or [] if r.get("status") != "outside"]
        rows.sort(key=lambda r: (abs(float(r.get("amount") or 0) - amount), r.get("serial") or 0))
        return rows[:limit]

    def _quick_link(self, row_ids: list[str], rows_total: float, pays: list[dict[str, Any]]) -> None:
        paid = sum(float(p.get("amount") or 0) for p in pays)
        self._run(quick_link(self, row_ids, [p["ref"] for p in pays], rows_total=rows_total, paid_total=paid))

    def payment_candidates(self, amount: float, limit: int = 8) -> list[dict[str, Any]]:
        """Unlinked chat payments, closest amount first."""
        pays = [p for p in (self._analysis or {}).get("payments") or [] if p.get("status") == "not_linked"]
        pays.sort(key=lambda p: (abs(float(p.get("amount") or 0) - amount), p.get("time") or ""))
        return pays[:limit]

    # ── manual actions

    @staticmethod
    def _run(coro) -> None:
        from tahmeed.ui.async_utils import schedule_coro

        schedule_coro(coro)

    def _link_payments(self, pays: list[dict[str, Any]], row_ids: list[str] | None = None) -> None:
        if not pays:
            return
        _, link = link_context(self._analysis, ref=pays[0]["ref"])
        current = {"row_ids": link.get("row_ids"), "payment_refs": link.get("payment_refs")} if link else None
        open_link_dialog(self, pays, preselect=row_ids or (current or {}).get("row_ids"),
                         current=current, on_context=self._context_for_payment,
                         report_id=getattr(self, "_report_id", None), sheet=self._link_sheet())

    def _link_selected(self) -> None:
        """Ctrl+L: the highlighted payments (this tab, else Unlinked chat) with
        the day entries highlighted in Unlinked entries."""
        key = self.tabs.current
        pays = self._selected_lines(key) if TAB_KIND[key] == "pay" else self._selected_lines("chat")
        rows = self._selected_lines(key) if TAB_KIND[key] == "row" else self._selected_lines("entries")
        self._link_payments(pays, [i for r in rows for i in r["ids"]])

    def _context_for_payment(self, pay: dict[str, Any]) -> None:
        self.context_requested.emit(None, pay)

    def _change_link(self) -> None:
        if self._selected_row:
            line = self._selected_row
            pays, link = link_context(self._analysis, row_ids=line["ids"])
        elif self._selected_pay:
            pays, link = link_context(self._analysis, ref=self._selected_pay["ref"])
            pays = pays or [self._selected_pay]
        else:
            return
        current = {"row_ids": link.get("row_ids"), "payment_refs": link.get("payment_refs")} if link else None
        open_link_dialog(self, pays, preselect=(current or {}).get("row_ids"), current=current,
                         on_context=self._context_for_payment, report_id=getattr(self, "_report_id", None),
                         sheet=self._link_sheet())

    def _unlink(self) -> None:
        if self._selected_row:
            line = self._selected_row
            if line.get("status") == "outside":
                self._run(mark_outside(self, line["ids"], clear=True))
                return
            _, link = link_context(self._analysis, row_ids=line["ids"])
            if link:
                self._run(unlink_with_reason(self, link_id=link["id"], row_ids=list(line["ids"]),
                                             refs=list(link.get("payment_refs") or [])))
        elif self._selected_pay:
            p = self._selected_pay
            if p.get("override") in ("internal", "not_ours"):
                self._run(clear_payment_status(self, [p["ref"]]))
                return
            _, link = link_context(self._analysis, ref=p["ref"])
            if link:
                self._run(unlink_with_reason(self, link_id=link["id"], row_ids=list(link.get("row_ids") or []),
                                             refs=[p["ref"]]))

    def _on_changed(self, day_from: Any, day_to: Any) -> None:
        """A manual action somewhere touched these days: reload if they overlap."""
        try:
            a = date.fromisoformat(str(day_from)) if day_from else None
            b = date.fromisoformat(str(day_to)) if day_to else a
        except ValueError:
            a = b = None
        if a is None or (a <= self._end and (b or a) >= self._start):
            self.refresh()

    def _open_context(self) -> None:
        self.context_requested.emit(self._selected_row, self._selected_pay if not self._selected_row else None)

    # ── proof pack (Phase 6)

    def _pack(self) -> None:
        from tahmeed.ui.accountant.proof.exports import run_export

        start, end, report_id, sheet = self._start, self._end, self._report_id, self._sheet
        run_export(self, self.pack_btn,
                   lambda: proof_service.proof_pack(start, end, report_id=report_id,
                                                    sheet=None if report_id else sheet),
                   kind="Proof pack")

    # ── upload

    def _upload(self) -> None:
        from tahmeed.ui.accountant.proof.upload_dialog import UploadDialog

        dlg = UploadDialog(self._start, self._end, register_rows=self._register_hint(), parent=self)
        dlg.imported.connect(self._after_import)
        dlg.exec()

    def _register_hint(self) -> tuple[int, float]:
        t = (self._analysis or {}).get("totals") or {}
        return int(t.get("register_rows") or 0), float(t.get("register_total") or 0)

    def _after_import(self, start: date, end: date, report_id: str) -> None:
        proof_service.invalidate()
        self._start, self._end = start, end
        self._report_id = report_id or None
        self.range_btn.setText(fmt_range(start, end))
        if not self._sheet_chosen:
            self._show_sheet(start)
        self._sync_sheet_picker()
        self.refresh(fresh=True)
        self.range_changed.emit(start, end)

    # used by tests
    @property
    def analysis(self) -> dict[str, Any] | None:
        return self._analysis


class ProofPage(QWidget):
    """Proof page: Main screen and, on demand, the full context (← Back)."""

    high_checks_changed = Signal(int)
    open_register_row = Signal(object, str)  # date, transaction id

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        lay.addWidget(self.stack)
        self.main = ProofMain()
        self.stack.addWidget(self.main)
        self._context = None
        self.main.high_checks_changed.connect(self.high_checks_changed)
        self.main.context_requested.connect(self.open_context)
        self.main.search_picked.connect(self.open_hit)

    def set_range(self, start: date, end: date | None = None) -> None:
        self.stack.setCurrentWidget(self.main)
        self.main.set_range(start, end)

    def refresh(self) -> None:
        if self.main.analysis is None:
            self.main.refresh()

    def context_view(self):
        if self._context is None:
            from tahmeed.ui.accountant.proof.context_view import ContextView

            self._context = ContextView()
            self._context.back.connect(lambda: self.stack.setCurrentWidget(self.main))
            self.stack.addWidget(self._context)
        return self._context

    def open_context(self, row: dict[str, Any] | None, payment: dict[str, Any] | None) -> None:
        view = self.context_view()
        view.open_for(row=row, payment=payment, analysis=self.main.analysis or {})
        self.stack.setCurrentWidget(view)

    def open_hit(self, kind: str, hit: dict[str, Any]) -> None:
        """A search result: jump to its day, then open what it is linked to —
        the register row, else the payment, else the file."""
        from tahmeed.ui.async_utils import schedule_coro

        day = None
        try:
            day = date.fromisoformat(hit.get("day") or "")
        except ValueError:
            pass
        if day is not None:
            self.main.set_range(day)
        rows = [r for r in hit.get("rows") or [] if ":" not in str(r.get("id"))]
        if rows:
            self.open_transaction(str(rows[0]["id"]))
            return
        ref = hit.get("ref") or hit.get("payment_ref")
        if ref and day is not None:
            schedule_coro(self._open_payment(day, ref))
            return
        if kind == "file" and hit.get("stored"):
            open_proof_file(self, hit["sha256"], hit.get("name") or "")
            return
        self.stack.setCurrentWidget(self.main)

    async def _open_payment(self, day: date, ref: str) -> None:
        try:
            analysis = await proof_service.get_analysis(day, day)
        except Exception:  # noqa: BLE001 — the day is still shown
            return
        pay = next((p for p in analysis.get("payments") or [] if p.get("ref") == ref), None)
        if pay is None:
            return
        view = self.context_view()
        view.open_for(row=None, payment=pay, analysis=analysis)
        self.stack.setCurrentWidget(view)

    def open_transaction(self, tx_id: str) -> None:
        """Register → Proof: the full context of one register row."""
        view = self.context_view()
        view.open_transaction(tx_id)
        self.stack.setCurrentWidget(view)


__all__ = ["ProofMain", "ProofPage", "fmt_range"]
