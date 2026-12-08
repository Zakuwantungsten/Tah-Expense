"""
CashierDashboard — Accountant-style chrome + sidebar navigation.

Layout:
  ┌─ Title bar (TAHMEED COACH — Cashier Edition) ──────────────────────────────┐
  ├─ Menu bar (File / Edit / View / Cashier / Reports / Window / Help) ────────┤
  ├─ Connectivity banner ──────────────────────────────────────────────────────┤
  ┌─ Sidebar (220px, navy #1B2B4B, collapsible) ─┬─ Content Area ──────────────┐
  │  Overview  ·  Browse                         │  [Stacked pages]            │
  │  ENTRY / INBOX / ITEMS                       │                             │
  │  [Collapse]                                  │                             │
  └──────────────────────────────────────────────┴─────────────────────────────┘
  ── Status bar (Cashier Mode) ─────────────────────────────────────────────────
"""

import asyncio
from datetime import date
from typing import Optional

import qtawesome as qta

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QStackedWidget,
    QFrame, QLabel, QLineEdit, QPushButton, QDialog, QMessageBox,
    QSizePolicy, QDateEdit,
)
from PySide6.QtCore import Qt, Signal, QDate, QSize, QTimer
from PySide6.QtGui import QFont, QFontMetrics, QKeySequence, QShortcut

from tahmeed.config import APP_NAME, APP_VERSION, COMPANY_NAME
from tahmeed.models.user import User
from tahmeed.services.category_service import get_payment_target_categories
from tahmeed.ui.accountant.date_filters import style_calendar_popup
from tahmeed.ui.accountant.title_bar import AccountantTitleBar
from tahmeed.ui.dialogs.change_password_dialog import ChangePasswordDialog
from tahmeed.ui.cashier.menu_bar import CashierMenuBar
from tahmeed.ui.cashier.sidebar import CashierSidebarWidget
from tahmeed.ui.cashier.excel_grid import DailyRegister
from tahmeed.ui.cashier.entry_form import EntryForm
from tahmeed.ui.cashier.overview import CashierOverview
from tahmeed.ui.cashier.transactions_table import TransactionBrowser
from tahmeed.ui.cashier.cashier_category_view import CashierCategoryView
from tahmeed.ui.cashier.rejected_view import RejectedView
from tahmeed.ui.cashier.drafts_view import DraftsView, fetch_draft_badge_count
from tahmeed.ui.cashier.saved_view import SavedView
from tahmeed.ui.cashier.day_issues import DayIssuesWidget
from tahmeed.ui.cashier.trash import CashierTrashWidget
from tahmeed.ui.widgets.circuit_geometry import wrap_circuit_page

_APP_BG = "#F4F6F8"
_BORDER = "#E5E7EB"
_WHITE  = "#FFFFFF"
_BLUE   = "#0077C5"
_NAVY   = "#1B2B4B"
_GOLD   = "#B18E5E"
_T1     = "#111827"
_T2     = "#6B7280"
_BTN_H  = 30  # slim professional control height
_BADGE_RED = "#DC2626"  # same red as the sidebar / Import tab badges
_TAB_H = 32
_TAB_BADGE_H = 18
_SEARCH_H = 34

# ── Button styles ────────────────────────────────────────────────────────────────
# Filled primary (Save), outlined secondaries, warm cancel, gold submit.
# Selectors cover QPushButton (Search) and QToolButton (Export…Submit).
_BTN_BASE = (
    f"border-radius:5px;font-size:12px;font-weight:600;"
    f"font-family:'Segoe UI',sans-serif;padding:0 12px;min-height:{_BTN_H}px;"
)


def _btn_style(kind: str) -> str:
    if kind == "primary":
        bg, border, hover, pressed, disabled = (
            _BLUE, _BLUE, "#0369A1", "#075985",
            "background:#93C5FD;border-color:#93C5FD;color:#EFF6FF;",
        )
        color = "#FFFFFF"
    elif kind == "submit":
        bg, border, hover, pressed, disabled = (
            _GOLD, _GOLD, "#9A784C", "#84653F",
            "background:#D6C4A8;border-color:#D6C4A8;color:#FFF8EF;",
        )
        color = "#FFFFFF"
    elif kind == "active":
        bg, border, hover, pressed, disabled = (
            "#D97706", "#D97706", "#B45309", "#92400E",
            "color:#9CA3AF;border-color:#E5E7EB;",
        )
        color = "#FFFFFF"
    else:  # secondary
        bg, border, hover, pressed, disabled = (
            "#FFFFFF", "#D1D5DB", "#F9FAFB", "#F3F4F6",
            "color:#9CA3AF;border-color:#E5E7EB;",
        )
        color = "#374151"
        hover = "#F9FAFB"
        # secondary hover also tweaks border
        return (
            f"QPushButton, QToolButton{{background:{bg};color:{color};"
            f"border:1px solid {border};{_BTN_BASE}}}"
            f"QPushButton:hover, QToolButton:hover{{background:{hover};border-color:#9CA3AF;}}"
            f"QPushButton:pressed, QToolButton:pressed{{background:{pressed};}}"
            f"QPushButton:disabled, QToolButton:disabled{{{disabled}}}"
        )
    return (
        f"QPushButton, QToolButton{{background:{bg};color:{color};"
        f"border:1px solid {border};{_BTN_BASE}}}"
        f"QPushButton:hover, QToolButton:hover{{background:{hover};border-color:{hover};}}"
        f"QPushButton:pressed, QToolButton:pressed{{background:{pressed};border-color:{pressed};}}"
        f"QPushButton:disabled, QToolButton:disabled{{{disabled}}}"
    )


_BTN_STYLES = {
    "primary": _btn_style("primary"),
    "secondary": _btn_style("secondary"),
    "active": _btn_style("active"),
    "submit": _btn_style("submit"),
}


# ── QuickBooks-style document header ─────────────────────────────────────────────

_STACK_ROW_KEYS = ("totals", "parked", "combined")
_STACK_ROW_LABELS = {
    "totals": "Totals",
    "parked": "P. totals",
    "combined": "Combined",
}


def _fmt_tzs(amount: float) -> str:
    return f"TZS {amount:,.0f}" if amount else "—"


def _fmt_usd(amount: float) -> str:
    return f"USD {amount:,.2f}" if amount else "—"


def _money_stack_labels(
    accent: str = "#111827",
) -> tuple[QWidget, dict[str, QLabel]]:
    """Three labeled value rows: Totals / P. totals / Combined (compact)."""
    wrap = QWidget()
    wrap.setStyleSheet("background: transparent;")
    vl = QVBoxLayout(wrap)
    vl.setContentsMargins(0, 0, 0, 0)
    vl.setSpacing(0)
    out: dict[str, QLabel] = {}
    for key in _STACK_ROW_KEYS:
        row = QWidget()
        row.setStyleSheet("background: transparent;")
        hl = QHBoxLayout(row)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(4)
        k_color = (
            "#B45309" if key == "parked"
            else "#0077C5" if key == "combined"
            else "#6B7280"
        )
        v_color = (
            "#B45309" if key == "parked"
            else accent if key != "combined"
            else "#111827"
        )
        k_lbl = QLabel(_STACK_ROW_LABELS[key])
        k_lbl.setStyleSheet(
            f"font-size: 8px; color: {k_color}; font-weight: 600;"
            " letter-spacing: 0.2px; font-family: 'Segoe UI', sans-serif;"
            " background: transparent; padding: 0;"
        )
        v_lbl = QLabel("—")
        v_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        fw = "700" if key == "combined" else "600"
        # Figures only — keep label size and tile box width/height unchanged.
        v_lbl.setStyleSheet(
            f"font-size: 11px; color: {v_color}; font-weight: {fw};"
            " font-family: 'Segoe UI', sans-serif; background: transparent;"
            " padding: 0;"
        )
        hl.addWidget(k_lbl, 0, Qt.AlignVCenter)
        hl.addWidget(v_lbl, 1, Qt.AlignVCenter)
        vl.addWidget(row)
        out[key] = v_lbl
    return wrap, out


class _QBDocHeader(QFrame):
    """Document summary header: title + Merged badge + KPI tiles.

    Money tiles (Refund / Total USD / Total) stack My, Parked, and Combined.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("qbDocHeader")
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.setStyleSheet(
            "QFrame#qbDocHeader {"
            "  background: #ffffff;"
            "  border-bottom: 2px solid #0077C5;"
            "}"
        )
        self._view_date: Optional[date] = date.today()

        hl = QHBoxLayout(self)
        hl.setContentsMargins(0, 2, 10, 2)
        hl.setSpacing(0)

        accent = QFrame()
        accent.setFixedWidth(4)
        accent.setStyleSheet("background: #0077C5; border: none;")
        hl.addWidget(accent)
        hl.addSpacing(8)

        # Title block + optional Merged badge
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        title_row.setContentsMargins(0, 0, 0, 0)

        title_vl = QVBoxLayout()
        title_vl.setSpacing(0)
        title_vl.setContentsMargins(0, 0, 0, 0)
        title_lbl = QLabel("Daily Register")
        title_lbl.setStyleSheet(
            f"font-size: 13px; font-weight: 700; color: {_NAVY};"
            " font-family: 'Segoe UI', sans-serif; background: transparent;"
            " padding: 0;"
        )
        sub_lbl = QLabel("Cashier  ·  Expense Entry")
        sub_lbl.setStyleSheet(
            "font-size: 9px; color: #9CA3AF;"
            " font-family: 'Segoe UI', sans-serif; background: transparent;"
            " padding: 0;"
        )
        title_vl.addWidget(title_lbl)
        title_vl.addWidget(sub_lbl)

        title_row.addLayout(title_vl)

        self._merged_badge = QLabel("MERGED VIEW")
        self._merged_badge.setAlignment(Qt.AlignCenter)
        self._merged_badge.setFixedHeight(18)
        self._merged_badge.setStyleSheet(
            f"QLabel{{background:transparent;color:{_GOLD};border:1px solid {_GOLD};"
            f"border-radius:9px;padding:0 8px;font-size:9px;font-weight:700;"
            f"letter-spacing:0.4px;font-family:'Segoe UI',sans-serif;}}"
        )
        self._merged_badge.hide()
        title_row.addWidget(self._merged_badge, 0, Qt.AlignVCenter)

        self._draft_status = QLabel("")
        self._draft_status.setAlignment(Qt.AlignCenter)
        self._draft_status.setFixedHeight(18)
        self._draft_status.setStyleSheet(
            "QLabel{background:transparent;color:#B45309;border:1px solid #FCD34D;"
            "border-radius:9px;padding:0 8px;font-size:9px;font-weight:700;"
            "letter-spacing:0.3px;font-family:'Segoe UI',sans-serif;}"
        )
        self._draft_status.hide()
        title_row.addWidget(self._draft_status, 0, Qt.AlignVCenter)

        title_row.addStretch()

        hl.addLayout(title_row, 1)

        sep0 = QFrame()
        sep0.setFrameShape(QFrame.VLine)
        sep0.setStyleSheet("color: #E5E7EB;")
        hl.addWidget(sep0)

        # ENTRIES + TODAY stay single-value; money tiles stack My / Parked / Combined.
        simple_cfg = [
            ("ENTRIES", "—", "#6B7280"),
            ("TODAY", date.today().strftime("%d %b %Y"), "#6B7280"),
        ]
        self._lbl_date = None
        self._val_entries: QLabel
        self._val_today: QLabel
        for i, (label, init_val, lbl_color) in enumerate(simple_cfg):
            if i > 0:
                sep = QFrame()
                sep.setFrameShape(QFrame.VLine)
                sep.setStyleSheet("color: #E5E7EB;")
                hl.addWidget(sep)

            tile = QWidget()
            tile.setFixedWidth(100)
            tile_vl = QVBoxLayout(tile)
            tile_vl.setContentsMargins(8, 2, 8, 2)
            tile_vl.setSpacing(0)

            lbl = QLabel(label)
            lbl.setStyleSheet(
                f"font-size: 8px; color: {lbl_color}; font-weight: 600;"
                " letter-spacing: 0.4px; font-family: 'Segoe UI', sans-serif;"
                " background: transparent; padding: 0;"
            )
            val = QLabel(init_val)
            val.setStyleSheet(
                "font-size: 11px; color: #111827; font-weight: 700;"
                " font-family: 'Segoe UI', sans-serif; background: transparent;"
                " padding: 0;"
            )
            tile_vl.addWidget(lbl)
            tile_vl.addWidget(val)
            if label == "TODAY":
                self._lbl_date = lbl
            if label == "ENTRIES":
                self._val_entries = val
            else:
                self._val_today = val
            hl.addWidget(tile, 0, Qt.AlignVCenter)

        money_cfg = [
            ("REFUND TO FLOAT", "#EA580C", "#EA580C"),
            ("TOTAL USD", "#6B7280", "#111827"),
            ("TOTAL", "#6B7280", "#111827"),
        ]
        self._stack_refund: dict[str, QLabel]
        self._stack_usd: dict[str, QLabel]
        self._stack_tzs: dict[str, QLabel]
        stacks: list[dict[str, QLabel]] = []
        for label, lbl_color, accent in money_cfg:
            sep = QFrame()
            sep.setFrameShape(QFrame.VLine)
            sep.setStyleSheet("color: #E5E7EB;")
            hl.addWidget(sep)

            tile = QWidget()
            tile.setFixedWidth(150)
            tile_vl = QVBoxLayout(tile)
            tile_vl.setContentsMargins(8, 2, 8, 2)
            tile_vl.setSpacing(1)

            lbl = QLabel(label)
            lbl.setStyleSheet(
                f"font-size: 8px; color: {lbl_color}; font-weight: 600;"
                " letter-spacing: 0.4px; font-family: 'Segoe UI', sans-serif;"
                " background: transparent; padding: 0;"
            )
            wrap, stack = _money_stack_labels(accent=accent)
            tile_vl.addWidget(lbl)
            tile_vl.addWidget(wrap)
            stacks.append(stack)
            hl.addWidget(tile, 0, Qt.AlignVCenter)

        self._stack_refund, self._stack_usd, self._stack_tzs = stacks

    def set_merged(self, merged: bool) -> None:
        self._merged_badge.setVisible(bool(merged))

    def set_register_status(self, draft_count: int, submitted_count: int) -> None:
        parts = []
        if draft_count:
            parts.append(f"{draft_count} draft")
        if submitted_count:
            parts.append(f"{submitted_count} submitted")
        if parts:
            self._draft_status.setText(" · ".join(parts))
            self._draft_status.show()
        else:
            self._draft_status.hide()

    def update_stats(
        self,
        n_entries: int,
        total_tzs: float,
        total_usd: float,
        refund_total: float,
        register_date=None,
        parked_tzs: float = 0.0,
        parked_usd: float = 0.0,
        parked_refund: float = 0.0,
    ) -> None:
        self._val_entries.setText(f"{n_entries} entr{'y' if n_entries == 1 else 'ies'}")
        self._set_stack(
            self._stack_tzs,
            total_tzs,
            parked_tzs,
            fmt=_fmt_tzs,
        )
        self._set_stack(
            self._stack_usd,
            total_usd,
            parked_usd,
            fmt=_fmt_usd,
        )
        self._set_stack(
            self._stack_refund,
            refund_total,
            parked_refund,
            fmt=_fmt_tzs,
        )
        if register_date is None:
            self.clear_view_date()
        else:
            self.set_view_date(register_date)

    @staticmethod
    def _set_stack(
        stack: dict[str, QLabel],
        my_amount: float,
        parked_amount: float,
        *,
        fmt,
    ) -> None:
        combined = float(my_amount or 0.0) + float(parked_amount or 0.0)
        stack["totals"].setText(fmt(float(my_amount or 0.0)))
        stack["parked"].setText(fmt(float(parked_amount or 0.0)))
        stack["combined"].setText(fmt(combined))

    def clear_view_date(self) -> None:
        """Blank New table — no reconciled day yet."""
        self._view_date = None
        self._val_today.setText("—")
        if self._lbl_date is not None:
            self._lbl_date.setText("DATE")

    def set_view_date(self, d: date) -> None:
        """Show the register's calendar day — label is TODAY only when it is today."""
        if d is None:
            self.clear_view_date()
            return
        if hasattr(d, "date"):
            d = d.date()
        self._view_date = d
        self._val_today.setText(d.strftime("%d %b %Y"))
        if self._lbl_date is not None:
            if d == date.today():
                self._lbl_date.setText("TODAY")
            else:
                # Weekday + DATE so past/future days never read as "today"
                self._lbl_date.setText(d.strftime("%a").upper())


# ── Cheque inline label + field helpers ──────────────────────────────────────

def _qb_field_label(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setStyleSheet(
        "QLabel{"
        "  font-size: 11px; font-weight: 600; color: #6B7280;"
        "  font-family: 'Segoe UI', sans-serif;"
        "  background: transparent;"
        "}"
    )
    return lbl


def _qb_field_input(placeholder: str = "", *, width: int | None = None) -> QLineEdit:
    edit = QLineEdit()
    edit.setPlaceholderText(placeholder)
    edit.setFixedHeight(_BTN_H)
    if width is not None:
        edit.setFixedWidth(width)
    edit.setStyleSheet(
        "QLineEdit {"
        "  border: 1px solid #D1D5DB; border-radius: 5px;"
        "  padding: 0 8px; font-size: 12px;"
        "  color: #111827; background: #F3F4F6;"
        "  font-family: 'Segoe UI', sans-serif;"
        "}"
        "QLineEdit:focus {"
        "  border-color: #0077C5; background: #FFFFFF;"
        "}"
        "QLineEdit:read-only {"
        "  color: #6B7280; background: #F9FAFB;"
        "}"
    )
    return edit


def _qb_inline_field(label: str, placeholder: str, width: int) -> tuple[QWidget, QLineEdit]:
    """Label and input packed tight: Cheque [____]"""
    wrap = QWidget()
    wrap.setStyleSheet("background: transparent;")
    wrap.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
    row = QHBoxLayout(wrap)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(6)
    lbl = _qb_field_label(label)
    lbl.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
    row.addWidget(lbl, 0, Qt.AlignVCenter)
    edit = _qb_field_input(placeholder, width=width)
    edit.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
    row.addWidget(edit, 0, Qt.AlignVCenter)
    return wrap, edit


# Sentinel so QDateEdit can show "-" via specialValueText (date == minimumDate).
_RECONCILED_DATE_UNSET = QDate(1000, 1, 1)


def _qb_inline_date_field(label: str) -> tuple[QWidget, QDateEdit]:
    """Label + calendar: Reconciled Date [____] (shows "-" when unset)."""
    wrap = QWidget()
    wrap.setStyleSheet("background: transparent;")
    wrap.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
    row = QHBoxLayout(wrap)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(6)
    lbl = _qb_field_label(label)
    lbl.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
    row.addWidget(lbl, 0, Qt.AlignVCenter)
    edit = QDateEdit()
    edit.setCalendarPopup(True)
    edit.setDisplayFormat("dd MMM yyyy")
    edit.setMinimumDate(_RECONCILED_DATE_UNSET)
    edit.setSpecialValueText("-")
    edit.setDate(QDate.currentDate())
    edit.setFixedHeight(_BTN_H)
    edit.setFixedWidth(132)
    edit.setStyleSheet(
        "QDateEdit {"
        "  border: 1px solid #D1D5DB; border-radius: 5px;"
        "  padding: 0 6px; font-size: 12px;"
        "  color: #111827; background: #F3F4F6;"
        "  font-family: 'Segoe UI', sans-serif;"
        "}"
        "QDateEdit:focus {"
        "  border-color: #0077C5; background: #FFFFFF;"
        "}"
        "QDateEdit:read-only {"
        "  color: #6B7280; background: #F9FAFB;"
        "}"
    )
    style_calendar_popup(edit)
    edit.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
    row.addWidget(edit, 0, Qt.AlignVCenter)
    return wrap, edit


# ── Mode tab (icon + label + count badge + active underline) ─────────────────

class _ModeTab(QFrame):
    """Single Daily Register mode tab matching the icon-pill mock."""

    clicked = Signal()

    def __init__(self, label: str, icon_names: tuple[str, ...], parent=None):
        super().__init__(parent)
        self.setObjectName("modeTab")
        self.setCursor(Qt.PointingHandCursor)
        # Maximum: never absorb leftover bar width (Preferred was stretching My).
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self._active = False
        self._count = 0
        self._icon_names = icon_names

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(3)
        root.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)

        self._chip = QFrame()
        self._chip.setObjectName("modeTabChip")
        self._chip.setFixedHeight(_TAB_H)
        self._chip.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        chip_hl = QHBoxLayout(self._chip)
        chip_hl.setContentsMargins(12, 0, 10, 0)
        chip_hl.setSpacing(7)

        self._icon = QLabel()
        self._icon.setFixedSize(16, 16)
        self._icon.setAlignment(Qt.AlignCenter)
        self._icon.setAttribute(Qt.WA_TransparentForMouseEvents)
        chip_hl.addWidget(self._icon, 0, Qt.AlignVCenter)

        self._label = QLabel(label)
        self._label.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._label.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self._label.setStyleSheet(
            "QLabel{background:transparent;border:none;padding:0;"
            "font-family:'Segoe UI',sans-serif;font-size:12px;font-weight:600;}"
        )
        chip_hl.addWidget(self._label, 0, Qt.AlignVCenter)

        self._badge = QLabel("")
        self._badge.setAlignment(Qt.AlignCenter)
        self._badge.setFixedHeight(_TAB_BADGE_H)
        # Fixed: Preferred/Maximum + sizeHint/adjustSize was letting this pill
        # absorb leftover bar width after import (empty gray sausage).
        self._badge.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._badge.setFixedWidth(_TAB_BADGE_H)
        self._badge.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._badge.hide()
        chip_hl.addWidget(self._badge, 0, Qt.AlignVCenter)

        root.addWidget(self._chip, 0, Qt.AlignLeft)

        self._underline = QFrame()
        self._underline.setFixedHeight(3)
        self._underline.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._underline.setStyleSheet(
            f"QFrame{{background:{_BLUE};border:none;border-radius:1px;}}"
        )
        self._underline.hide()
        root.addWidget(self._underline, 0, Qt.AlignLeft)

        self._apply_style()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def set_active(self, active: bool) -> None:
        active = bool(active)
        if self._active == active:
            return
        self._active = active
        self._apply_style()

    @staticmethod
    def _badge_text(count: int) -> str:
        return f"{count:,}" if count < 1000 else "999+"

    def _fit_badge_width(self, text: str) -> None:
        """Size the count pill to the digits only — never to leftover bar width."""
        font = QFont("Segoe UI", 10)
        font.setBold(True)
        # padding:0 5px on each side from the badge stylesheet
        width = QFontMetrics(font).horizontalAdvance(text) + 12
        self._badge.setFixedWidth(max(_TAB_BADGE_H, min(width, 48)))

    def set_count(self, count: int) -> None:
        self._count = max(0, int(count or 0))
        if self._count <= 0:
            self._badge.clear()
            self._badge.hide()
            self._badge.setFixedWidth(_TAB_BADGE_H)
        else:
            text = self._badge_text(self._count)
            self._badge.setText(text)
            self._fit_badge_width(text)
            self._badge.show()
        self._apply_style()
        self._sync_underline_width()
        self.updateGeometry()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._sync_underline_width()

    def _sync_underline_width(self) -> None:
        w = max(24, self._chip.sizeHint().width())
        self._underline.setFixedWidth(w)

    def _qta_icon(self, color: str):
        for name in self._icon_names:
            try:
                return qta.icon(name, color=color)
            except Exception:
                continue
        return None

    def _apply_style(self) -> None:
        if self._active:
            fg = "#FFFFFF"
            chip_bg = _NAVY
            badge_bg = "#FFFFFF"
            badge_fg = _NAVY
            self._underline.show()
        else:
            fg = _NAVY
            chip_bg = "transparent"
            badge_bg = "#E5E7EB"
            badge_fg = _NAVY
            self._underline.hide()
        self._chip.setStyleSheet(
            f"QFrame#modeTabChip{{background:{chip_bg};border:none;"
            f"border-radius:{_TAB_H // 2}px;}}"
        )
        self._label.setStyleSheet(
            f"QLabel{{background:transparent;border:none;padding:0;color:{fg};"
            "font-family:'Segoe UI',sans-serif;font-size:12px;font-weight:600;}"
        )
        self._badge.setStyleSheet(
            f"QLabel{{background:{badge_bg};color:{badge_fg};"
            f"border-radius:{_TAB_BADGE_H // 2}px;padding:0 5px;"
            "font-family:'Segoe UI',sans-serif;font-size:10px;font-weight:700;}"
        )
        icon = self._qta_icon(fg)
        if icon is not None:
            self._icon.setPixmap(icon.pixmap(QSize(16, 16)))
        self._sync_underline_width()


# ── Action bar (mode / search / cheque) ─────────────────────────────────────

class _ActionBar(QFrame):
    """Search → icon tabs (My / Parked / Skipped / Merged); date / cheque on the right."""

    search_changed = Signal(str)
    mode_changed = Signal(str)  # "my" | "parked" | "skipped" | "merged"
    cheque_edited  = Signal(str)
    reconciled_date_changed = Signal(object)  # date

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("registerActionBar")
        self.setFixedHeight(52)
        # Transparent — page-level circuit shows through (no local motif).
        self.setAttribute(Qt.WA_StyledBackground, False)
        self.setAutoFillBackground(False)
        self.setStyleSheet(
            "QFrame#registerActionBar {"
            f"  background: transparent; border-bottom: 1px solid {_BORDER};"
            "}"
        )

        hl = QHBoxLayout(self)
        hl.setContentsMargins(16, 6, 16, 4)
        hl.setSpacing(10)

        # Pill search: magnifier | field | Ctrl+K
        search_wrap = QFrame()
        search_wrap.setObjectName("registerSearchPill")
        search_wrap.setFixedHeight(_SEARCH_H)
        search_wrap.setFixedWidth(250)
        search_wrap.setStyleSheet(
            "QFrame#registerSearchPill {"
            "  background:#F3F4F6; border:1px solid #E5E7EB;"
            f"  border-radius:{_SEARCH_H // 2}px;"
            "}"
        )
        self._search_wrap = search_wrap
        sw = QHBoxLayout(search_wrap)
        sw.setContentsMargins(12, 0, 8, 0)
        sw.setSpacing(6)

        search_icon = QLabel()
        search_icon.setFixedSize(16, 16)
        search_icon.setAttribute(Qt.WA_TransparentForMouseEvents)
        try:
            search_icon.setPixmap(
                qta.icon("fa5s.search", color="#9CA3AF").pixmap(QSize(14, 14))
            )
        except Exception:
            pass
        sw.addWidget(search_icon, 0, Qt.AlignVCenter)

        self._search = QLineEdit()
        self._search.setPlaceholderText("Search entries...")
        self._search.setClearButtonEnabled(True)
        self._search.setFrame(False)
        self._search.setStyleSheet(
            "QLineEdit {"
            "  border:none; background:transparent; padding:0;"
            "  font-size:12px; color:#111827;"
            "  font-family:'Segoe UI',sans-serif;"
            "}"
        )
        self._search.textChanged.connect(self.search_changed.emit)
        sw.addWidget(self._search, 1)

        shortcut_badge = QLabel("Ctrl + K")
        shortcut_badge.setAlignment(Qt.AlignCenter)
        shortcut_badge.setFixedHeight(20)
        shortcut_badge.setAttribute(Qt.WA_TransparentForMouseEvents)
        shortcut_badge.setStyleSheet(
            "QLabel{background:#E5E7EB;color:#6B7280;border-radius:6px;"
            "padding:0 6px;font-size:10px;font-weight:600;"
            "font-family:'Segoe UI',sans-serif;}"
        )
        sw.addWidget(shortcut_badge, 0, Qt.AlignVCenter)
        hl.addWidget(search_wrap, 0, Qt.AlignVCenter)

        def _vsep() -> QFrame:
            sep = QFrame()
            sep.setFrameShape(QFrame.VLine)
            sep.setFixedHeight(22)
            sep.setStyleSheet("QFrame{color:#E5E7EB;background:#E5E7EB;max-width:1px;}")
            return sep

        hl.addWidget(_vsep(), 0, Qt.AlignVCenter)

        toggle = QFrame()
        toggle.setObjectName("modeToggle")
        toggle.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        toggle.setStyleSheet(
            "QFrame#modeToggle{background:transparent;border:none;}"
        )
        tg = QHBoxLayout(toggle)
        tg.setContentsMargins(0, 0, 0, 0)
        tg.setSpacing(4)
        tg.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)

        self._my_btn = _ModeTab(
            "My entries",
            ("mdi.file-document-outline", "fa5s.file-alt"),
        )
        self._parked_btn = _ModeTab(
            "Parked",
            ("mdi.bookmark-outline", "mdi.bookmark", "fa5s.bookmark"),
        )
        self._skipped_btn = _ModeTab(
            "Skipped",
            ("mdi.skip-next-circle-outline", "mdi.skip-forward", "fa5s.forward"),
        )
        self._merged_btn = _ModeTab(
            "Merged",
            ("mdi.call-split", "mdi.source-merge", "fa5s.code-branch"),
        )
        self._my_btn.set_active(True)
        self._my_btn.clicked.connect(lambda: self._set_mode("my"))
        self._parked_btn.clicked.connect(lambda: self._set_mode("parked"))
        self._skipped_btn.clicked.connect(lambda: self._set_mode("skipped"))
        self._merged_btn.clicked.connect(lambda: self._set_mode("merged"))
        self._parked_btn.setToolTip(
            "Incorrect truck rows parked for follow-up (not saved) — "
            "fix the truck here, then Save to move them to My entries"
        )
        self._skipped_btn.setToolTip(
            "Rows skipped on import or Move to Skipped from duplicates — "
            "Revive onto My entries or Discard"
        )
        self._tabs = {
            "my": self._my_btn,
            "parked": self._parked_btn,
            "skipped": self._skipped_btn,
            "merged": self._merged_btn,
        }
        for tab in self._tabs.values():
            tg.addWidget(tab, 0, Qt.AlignVCenter)
        hl.addWidget(toggle, 0, Qt.AlignVCenter)
        hl.addWidget(_vsep(), 0, Qt.AlignVCenter)

        self._status = QLabel("")
        self._status.setStyleSheet(
            "QLabel{background:#FEF3C7;color:#92400E;border:1px solid #FDE68A;"
            "border-radius:5px;padding:2px 10px;font-size:11px;font-weight:600;"
            "font-family:'Segoe UI',sans-serif;}"
        )
        self._status.hide()
        self._transient_timer: Optional[QTimer] = None
        hl.addWidget(self._status, 0, Qt.AlignVCenter)

        hl.addStretch(1)

        # Compact group so labels stay next to their inputs on the right
        fields = QWidget()
        fields.setStyleSheet("background: transparent;")
        fields.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        fields_hl = QHBoxLayout(fields)
        fields_hl.setContentsMargins(0, 0, 0, 0)
        fields_hl.setSpacing(14)

        date_wrap, self._reconciled = _qb_inline_date_field("Reconciled Date")
        self._reconciled.dateChanged.connect(self._on_reconciled_date)
        fields_hl.addWidget(date_wrap)

        cheque_wrap, self._cheque = _qb_inline_field("Cheque", "Cheque no.…", 100)
        self._cheque.textEdited.connect(self.cheque_edited.emit)
        fields_hl.addWidget(cheque_wrap)

        hl.addWidget(fields, 0, Qt.AlignVCenter)

        self._search_shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        self._search_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        self._search_shortcut.activated.connect(self.focus_search)

    def focus_search(self) -> None:
        self._search.setFocus(Qt.ShortcutFocusReason)
        self._search.selectAll()

    def _on_reconciled_date(self, qd: QDate) -> None:
        if not qd.isValid() or qd == _RECONCILED_DATE_UNSET:
            return
        self.reconciled_date_changed.emit(date(qd.year(), qd.month(), qd.day()))

    def set_reconciled_date(self, d) -> None:
        """Sync the header calendar with the open Simple day without navigating.

        ``None`` shows "-" (unset reconciled date after New table).
        """
        if d is None:
            if self._reconciled.date() == _RECONCILED_DATE_UNSET:
                return
            self._reconciled.blockSignals(True)
            self._reconciled.setDate(_RECONCILED_DATE_UNSET)
            self._reconciled.blockSignals(False)
            return
        if hasattr(d, "date"):
            d = d.date()
        qd = QDate(d.year, d.month, d.day)
        if self._reconciled.date() == qd:
            return
        self._reconciled.blockSignals(True)
        self._reconciled.setDate(qd)
        self._reconciled.blockSignals(False)

    def set_cheque_value(self, cheque: str, editable: bool) -> None:
        """Refresh day-level Cheque header field without emitting edits."""
        self._cheque.blockSignals(True)
        if self._cheque.text() != (cheque or ""):
            self._cheque.setText(cheque or "")
        self._cheque.setReadOnly(not editable)
        self._cheque.blockSignals(False)

    def _set_mode(self, mode: str) -> None:
        mode = mode if mode in self._tabs else "my"
        self._apply_mode(mode)
        self.mode_changed.emit(mode)

    def _apply_mode(self, mode: str) -> None:
        for key, tab in self._tabs.items():
            tab.set_active(key == mode)

    def sync_mode(self, mode) -> None:
        """Reflect register mode without emitting (e.g. after cancel)."""
        if isinstance(mode, bool):
            mode = "merged" if mode else "my"
        mode = mode if mode in self._tabs else "my"
        self._apply_mode(mode)

    def set_my_count(self, count: int) -> None:
        self._my_btn.set_count(count)

    def set_parked_count(self, count: int) -> None:
        """Badge the Parked tab with how many rows need truck follow-up."""
        self._parked_btn.set_count(count)

    def set_skipped_count(self, count: int) -> None:
        """Badge the Skipped tab with how many local skipped rows exist."""
        self._skipped_btn.set_count(count)

    def set_merged_count(self, count: int) -> None:
        self._merged_btn.set_count(count)

    def set_register_status(self, draft_count: int, submitted_count: int) -> None:
        """Quiet draft/submitted hint next to mode tabs (replaces old doc-header badge)."""
        if getattr(self, "_edit_active", False):
            return
        parts = []
        if draft_count:
            parts.append(f"{draft_count} draft")
        if submitted_count:
            parts.append(f"{submitted_count} submitted")
        if parts:
            self._status.setText(" · ".join(parts))
            self._status.setStyleSheet(
                "QLabel{background:transparent;color:#B45309;border:1px solid #FCD34D;"
                "border-radius:5px;padding:2px 10px;font-size:10px;font-weight:700;"
                "font-family:'Segoe UI',sans-serif;}"
            )
            self._status.show()
        else:
            # Don't hide if a transient flash is showing
            if self._status.isVisible() and self._status.text().startswith("Edit mode"):
                return
            timer = getattr(self, "_transient_timer", None)
            if timer is not None and timer.isActive():
                return
            self._status.hide()

    def set_edit_state(self, active: bool, dirty_count: int = 0) -> None:
        """Show edit-mode status pill next to search."""
        self._edit_active = bool(active)
        self._clear_transient_status()
        if active:
            plural = "" if dirty_count == 1 else "s"
            self._status.setText(f"Edit mode  ·  {dirty_count} unsaved change{plural}")
            self._status.setStyleSheet(
                "QLabel{background:#FEF3C7;color:#92400E;border:1px solid #FDE68A;"
                "border-radius:5px;padding:2px 10px;font-size:11px;font-weight:600;"
                "font-family:'Segoe UI',sans-serif;}"
            )
            self._status.show()
        else:
            self._status.hide()

    def flash_transient_status(self, message: str, *, ms: int = 4500) -> None:
        """Deprecated inline path — Table page routes status to a floating toast.

        Kept for older callers/tests; clears any leftover inline flash only.
        """
        _ = (message, ms)
        self._clear_transient_status()

    def _clear_transient_status(self) -> None:
        timer = getattr(self, "_transient_timer", None)
        if timer is not None:
            timer.stop()
            timer.deleteLater()
            self._transient_timer = None
        # Leave edit-mode styling to set_edit_state; only hide free-floating flashes.
        if self._status.isVisible() and self._status.text().startswith("Edit mode"):
            return
        # Don't wipe draft/submitted amber status pills.
        text = (self._status.text() or "").strip().casefold()
        if "draft" in text or "submitted" in text:
            return
        self._status.hide()
        self._status.setText("")


class _TablePage(QWidget):
    """Register ribbon → My/Parked/Search/Cheque → grid (totals in grid footer)."""

    def __init__(self, register: DailyRegister, parent=None):
        super().__init__(parent)
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(0)

        from tahmeed.ui.widgets.register_ribbon_toolbar import RegisterRibbonToolbar
        self._qb_toolbar = RegisterRibbonToolbar()
        self._qb_toolbar.undo_clicked.connect(register.toolbar_undo)
        self._qb_toolbar.redo_clicked.connect(register.toolbar_redo)
        self._qb_toolbar.find_prev.connect(lambda: register.toolbar_find(-1))
        self._qb_toolbar.find_next.connect(lambda: register.toolbar_find(1))
        self._qb_toolbar.new_clicked.connect(register.toolbar_new_table)
        self._qb_toolbar.save_clicked.connect(register.save_rows)
        self._qb_toolbar.delete_clicked.connect(register.toolbar_delete)
        self._qb_toolbar.clear_table_clicked.connect(register.toolbar_clear_table)
        self._qb_toolbar.copy_clicked.connect(register.toolbar_copy_row)
        self._qb_toolbar.print_clicked.connect(register.toolbar_print)
        self._qb_toolbar.attach_clicked.connect(register.toolbar_attach)
        self._qb_toolbar.export_clicked.connect(register.export_as)
        self._qb_toolbar.import_clicked.connect(register.import_from_file)
        self._qb_toolbar.day_issues_clicked.connect(
            lambda: register.day_issues_requested.emit(register.current_date())
        )
        self._qb_toolbar.today_clicked.connect(
            lambda: register.navigate_to_date(date.today())
        )
        self._qb_toolbar.edit_clicked.connect(register.toggle_edit_mode)
        self._qb_toolbar.submit_clicked.connect(register.submit_for_verify)
        self._qb_toolbar.scan_duplicates_clicked.connect(
            register.scan_duplicates
        )
        self._qb_toolbar.font_larger_clicked.connect(register.toolbar_font_larger)
        self._qb_toolbar.font_smaller_clicked.connect(register.toolbar_font_smaller)
        self._qb_toolbar.wrap_clicked.connect(register.toolbar_toggle_wrap)
        self._qb_toolbar.filter_clicked.connect(register.toolbar_toggle_column_filters)
        register.font_size_changed.connect(
            lambda larger, smaller: self._qb_toolbar.set_font_size_controls_enabled(
                can_larger=larger, can_smaller=smaller
            )
        )
        register.wrap_state_changed.connect(self._qb_toolbar.set_wrap_active)
        register.column_filters_state_changed.connect(self._qb_toolbar.set_filter_active)
        self._qb_toolbar.set_font_size_controls_enabled(
            can_larger=register.can_increase_font(),
            can_smaller=register.can_decrease_font(),
        )
        self._qb_toolbar.set_wrap_active(register.wrap_is_active())
        self._qb_toolbar.set_filter_active(register.column_filters_enabled())
        register.attachment_count_changed.connect(self._qb_toolbar.set_attachment_count)
        register.edit_state_changed.connect(self._qb_toolbar.set_edit_state)
        register.save_busy_changed.connect(self._qb_toolbar.set_mutation_busy)
        register.dupes_scan_busy_changed.connect(
            self._qb_toolbar.set_dupes_scanning
        )
        register.save_busy_changed.connect(
            lambda busy: (
                None if busy
                else self._qb_toolbar.set_undo_redo_enabled(
                    can_undo=bool(register._undo_stack),
                    can_redo=bool(register._redo_stack),
                )
            )
        )
        register.undo_redo_changed.connect(
            lambda u, r: self._qb_toolbar.set_undo_redo_enabled(can_undo=u, can_redo=r)
        )
        self._qb_toolbar.set_undo_redo_enabled(
            can_undo=bool(register._undo_stack),
            can_redo=bool(register._redo_stack),
        )

        self._register = register
        self._action_bar = _ActionBar()
        from tahmeed.ui.widgets.nav_toast import NavToast

        self._status_toast = NavToast(self)
        self._action_bar.search_changed.connect(register.set_search)
        self._action_bar.mode_changed.connect(register.set_view_mode)
        self._action_bar.cheque_edited.connect(register.set_active_cheque)
        self._action_bar.reconciled_date_changed.connect(self._on_reconciled_date)
        register.edit_state_changed.connect(self._action_bar.set_edit_state)
        # Green success/info notices → floating toast (not the action-bar pill).
        register.transient_status.connect(self._flash_status_toast)
        register.mode_changed.connect(self._action_bar.sync_mode)
        register.register_status_updated.connect(self._action_bar.set_register_status)
        register.stats_updated.connect(self._sync_mode_tab_counts)
        register.parked_count_changed.connect(self._action_bar.set_parked_count)
        register.parked_count_changed.connect(self._qb_toolbar.set_parked_count)
        register.skipped_count_changed.connect(self._action_bar.set_skipped_count)
        register.skipped_count_changed.connect(self._qb_toolbar.set_skipped_count)
        register.mode_changed.connect(self._qb_toolbar.set_parked_mode)
        self._qb_toolbar.fix_parked_trucks_clicked.connect(
            register.open_parked_truck_correction
        )
        self._qb_toolbar.clear_parked_clicked.connect(register.clear_parked_bucket)
        self._qb_toolbar.revive_skipped_clicked.connect(
            lambda: register.revive_skipped_rows(all_rows=True)
        )
        self._qb_toolbar.discard_skipped_clicked.connect(
            self._on_discard_skipped
        )
        register.active_cheque_changed.connect(self._action_bar.set_cheque_value)
        register.stats_updated.connect(self._sync_reconciled_date)
        self._action_bar.set_reconciled_date(register.current_date())

        # 1) Excel-style ribbon  2) Search / mode tabs  3) Grid (+ footer totals)
        vl.addWidget(self._qb_toolbar)
        vl.addWidget(self._action_bar)
        vl.addWidget(register, 1)

    def _flash_status_toast(self, message: str) -> None:
        """Show register status notices as a bottom-right toast (not inline pill)."""
        text = (message or "").strip()
        if not text:
            return
        ms = 4500
        lower = text.casefold()
        if any(token in lower for token in ("duplicate", "dupes", "scan")):
            ms = 7000
        self._status_toast.show_success(text, ms=ms)

    def _sync_reconciled_date(self, *_args) -> None:
        self._action_bar.set_reconciled_date(self._register.current_date())

    def _sync_mode_tab_counts(self, *_args) -> None:
        """Keep My tab badge aligned with the live My money bucket."""
        try:
            my = self._register._my_money_bucket()
            self._action_bar.set_my_count(int(my.get("n") or 0))
        except Exception:
            pass

    def _on_discard_skipped(self) -> None:
        """Confirm then discard all local Skipped rows for the open day."""
        n = len(getattr(self._register, "_local_skipped", []) or [])
        if n <= 0:
            return
        from tahmeed.ui.dialogs.confirm_dialog import ask_confirm

        if not ask_confirm(
            self,
            title="Discard skipped?",
            heading=f"Discard {n} skipped row{'s' if n != 1 else ''}?",
            body="They will be removed from this device only. This cannot be undone.",
            accept_label="Discard",
            cancel_label="Cancel",
            destructive=True,
        ):
            return
        self._register.discard_skipped_rows(all_rows=True)

    def _on_reconciled_date(self, d) -> None:
        if not self._register.navigate_to_date(d):
            self._action_bar.set_reconciled_date(self._register.current_date())

    def set_chrome_maximized(self, maximized: bool) -> None:
        """Ribbon keeps labels; overflow handles narrow widths (sidebar open)."""
        self._qb_toolbar.set_compact(not bool(maximized))

    def set_submit_badge(self, count: int) -> None:
        """Mirror sidebar Saved/Drafts count on the ribbon Submit button."""
        self._qb_toolbar.set_submit_badge(count)


# ── CashierDashboard ─────────────────────────────────────────────────────────────

class CashierDashboard(QWidget):
    logout_requested = Signal()

    def __init__(self, user: User, parent=None):
        super().__init__(parent)
        self._user = user
        self._category_indices: dict[str, int] = {}
        self._day_issues_badge_timer = QTimer(self)
        self._day_issues_badge_timer.setSingleShot(True)
        self._day_issues_badge_timer.setInterval(2_000)
        self._day_issues_badge_timer.timeout.connect(self._run_debounced_day_issues_badge)
        self._build_ui()
        from tahmeed.ui.async_utils import schedule_coro
        schedule_coro(self._load_categories())

    def _mount_page(self, key: str, widget: QWidget) -> QWidget:
        """Wrap non-overview pages in the seeded circuit canvas host."""
        return wrap_circuit_page(widget, seed=key, bg=_APP_BG)

    def _build_ui(self) -> None:
        self.setObjectName("cashierDashboard")
        self.setStyleSheet(
            f"QWidget#cashierDashboard {{ background: {_APP_BG}; }}"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._sidebar = CashierSidebarWidget(user=self._user)
        self._sidebar.nav_selected.connect(self._on_nav)

        # ── QuickBooks-style chrome (matches Accountant Edition) ─────────────
        self._title_bar = AccountantTitleBar(
            user=self._user,
            edition="Cashier Edition",
        )
        self._title_bar.minimize_requested.connect(self._on_minimize)
        self._title_bar.maximize_requested.connect(self._on_maximize)
        self._title_bar.close_requested.connect(self._on_exit)
        root.addWidget(self._title_bar)

        self._menu_bar = CashierMenuBar(
            user_display_name=self._user.full_name or self._user.username,
        )
        self._menu_bar.bind(
            navigate=self._menu_navigate,
            toggle_sidebar=self._toggle_sidebar,
            refresh=self._refresh_current,
            change_password=self._on_change_password,
            logout=self.logout_requested.emit,
            exit_app=self._on_exit,
            about=self._on_about,
            find=self._on_find,
            register_help=self._on_register_save_help,
        )
        self._sidebar.items_changed.connect(self._menu_bar.set_item_entries)
        root.addWidget(self._menu_bar)

        from tahmeed.ui.widgets.connectivity_banner import ConnectivityBanner
        from tahmeed.ui.widgets.live_status_bar import LiveStatusBar

        self._connectivity_banner = ConnectivityBanner()
        root.addWidget(self._connectivity_banner)

        # ── Body = sidebar + content ───────────────────────────────────────────
        body = QWidget()
        body.setObjectName("cashierBody")
        body.setStyleSheet(f"QWidget#cashierBody {{ background: {_APP_BG}; }}")
        body_hl = QHBoxLayout(body)
        body_hl.setContentsMargins(0, 0, 0, 0)
        body_hl.setSpacing(0)

        body_hl.addWidget(self._sidebar)

        vline = QFrame()
        vline.setFrameShape(QFrame.VLine)
        vline.setFixedWidth(1)
        vline.setStyleSheet("background: #E5E7EB;")
        body_hl.addWidget(vline)

        # ── Stacked content ────────────────────────────────────────────────────
        self._stack = QStackedWidget()
        self._stack.setObjectName("contentStack")
        self._stack.setStyleSheet(
            f"QStackedWidget#contentStack {{ background: {_APP_BG}; }}"
        )

        # index 0 — Overview (keeps its own lattice; do not wrap)
        self._overview = CashierOverview(user=self._user)
        self._stack.addWidget(self._overview)

        # index 1 — Table (action bar + DailyRegister)
        self._register = DailyRegister(user=self._user, categories=[])
        self._table_page = _TablePage(self._register)
        self._stack.addWidget(self._mount_page("table", self._table_page))

        # index 2 — Entry Form
        self._form = EntryForm(user=self._user)
        self._stack.addWidget(self._mount_page("form", self._form))

        # index 3 — Drafts inbox
        self._drafts_view = DraftsView(user=self._user, show_all_cashiers=False)
        self._stack.addWidget(self._mount_page("drafts", self._drafts_view))

        # index 4 — Saved (flat saved-but-not-submitted list)
        self._saved_view = SavedView(user=self._user, show_all_cashiers=False)
        self._stack.addWidget(self._mount_page("saved", self._saved_view))

        # index 5 — Day Issues
        self._day_issues = DayIssuesWidget(
            user=self._user,
            row_source=self._register.day_issues_row_source,
            apply_live=self._register.apply_description_mapping_to_open_rows,
            local_days=self._register.day_issues_local_days,
        )
        self._day_issues.open_register.connect(self._on_day_issues_open_register)
        self._day_issues.issues_changed.connect(self._on_day_issues_badge)
        self._day_issues.auto_fill_maps_changed.connect(
            self._register.set_auto_fill_from_maps
        )
        # Badge updates via issues_changed after map; do not re-collect.
        self._stack.addWidget(self._mount_page("day_issues", self._day_issues))

        # index 6 — Rejected entries
        self._rejected_view = RejectedView(user=self._user)
        self._stack.addWidget(self._mount_page("rejected", self._rejected_view))

        # index 7 — Browse (embedded)
        self._browser = TransactionBrowser(
            user=self._user,
            can_manage_uploads=False,
        )
        self._browser.go_to_date.connect(self._on_go_to_date)
        self._browser.go_to_tx.connect(self._on_go_to_tx)
        self._browser.go_to_upload.connect(self._on_go_to_upload)
        self._stack.addWidget(self._mount_page("browse", self._browser))

        # index 8 — Trash (own soft-trash + accountant-confirmed)
        self._trash_view = CashierTrashWidget(user=self._user)
        self._trash_view.count_changed.connect(self._on_trash_badge)
        self._trash_view.open_register_after_restore.connect(
            self._on_trash_open_register
        )
        self._stack.addWidget(self._mount_page("trash", self._trash_view))

        # index 9 — Receipts (chase / inbox / manual link)
        from tahmeed.ui.widgets.receipt_chase_panel import ReceiptChasePanel

        self._receipts = ReceiptChasePanel()
        self._stack.addWidget(self._mount_page("receipts", self._receipts))

        self._stack.setCurrentIndex(0)
        body_hl.addWidget(self._stack, 1)

        root.addWidget(body, 1)
        root.addWidget(
            LiveStatusBar(
                object_name="cashierStatusBar",
                mode_label="Cashier Mode",
                dark=False,
            )
        )

        # ── Signal wiring ──────────────────────────────────────────────────────
        self._form.transaction_saved.connect(lambda _: self._register.refresh())
        self._form.trash_changed.connect(self._on_register_trash_changed)
        self._drafts_view.open_register_date.connect(self._on_drafts_open_register)
        self._drafts_view.drafts_submitted.connect(self._note_submitted_drafts)
        self._drafts_view.drafts_changed.connect(self._on_drafts_data_changed)
        self._saved_view.open_merged_date.connect(self._on_saved_open_merged)
        self._saved_view.drafts_submitted.connect(self._note_submitted_drafts)
        self._saved_view.drafts_changed.connect(self._on_drafts_data_changed)
        from tahmeed.ui.async_utils import schedule_coro

        self._register.rows_saved.connect(
            lambda _: schedule_coro(self._refresh_draft_badge())
        )
        self._register.drafts_submitted.connect(self._note_submitted_drafts)
        self._register.drafts_changed.connect(self._on_register_drafts_changed)
        self._register.rows_saved.connect(lambda _: self._saved_view.refresh())
        self._register.drafts_changed.connect(self._saved_view.refresh)
        self._register.day_issues_requested.connect(self._on_open_day_issues)
        self._register.rows_saved.connect(
            lambda _: self._on_day_issues_data_changed()
        )
        self._register.drafts_changed.connect(self._on_day_issues_data_changed)
        self._register.day_issues_source_changed.connect(self._on_day_issues_source_changed)
        self._register.trash_changed.connect(self._on_register_trash_changed)

        schedule_coro(self._refresh_draft_badge())
        schedule_coro(self._refresh_day_issues_badge())
        schedule_coro(self._refresh_trash_badge())
        schedule_coro(self._refresh_receipt_storage_badge())
        self._storage_health_timer = QTimer(self)
        self._storage_health_timer.setInterval(30_000)
        self._storage_health_timer.timeout.connect(
            lambda: schedule_coro(self._refresh_receipt_storage_badge())
        )
        self._storage_health_timer.start()


    async def _refresh_receipt_storage_badge(self) -> None:
        from tahmeed.services.receipt_storage_service import get_storage_health

        try:
            health = await get_storage_health()
        except Exception:
            return
        down = 0 if health.get("healthy", True) else 1
        if hasattr(self._sidebar, "set_receipts_storage_badge"):
            self._sidebar.set_receipts_storage_badge(down)

    def _on_import(self) -> None:
        self._on_nav("table")
        asyncio.ensure_future(self._register._run_daily_import())

    async def prepare_to_leave(self) -> bool:
        """Prompt to save/discard unsaved table entries before logout or exit."""
        return await self._register.confirm_leave()

    # ── Chrome helpers ──────────────────────────────────────────────────────────

    def _toggle_sidebar(self) -> None:
        self._sidebar.toggle_collapsed()

    def _host_window(self):
        return self.window()

    def _on_minimize(self) -> None:
        win = self._host_window()
        if win is not None:
            win.showMinimized()

    def _on_maximize(self) -> None:
        win = self._host_window()
        if win is None:
            return
        if win.isMaximized():
            win.showNormal()
            self._title_bar.set_maximized(False)
        else:
            win.showMaximized()
            self._title_bar.set_maximized(True)

    def _on_exit(self) -> None:
        win = self._host_window()
        if win is not None:
            win.close()

    def _menu_navigate(self, key: str) -> None:
        self._on_nav(key)

    def _refresh_current(self) -> None:
        widget = self._stack.currentWidget()
        refresh = getattr(widget, "refresh", None)
        if callable(refresh):
            refresh()

    def sync_chrome_maximized(self, maximized: bool) -> None:
        """Keep title-bar restore/maximize icon in sync with the host window."""
        self._title_bar.set_maximized(maximized)
        self._table_page.set_chrome_maximized(maximized)
        form_tb = getattr(self._form, "_qb_toolbar", None)
        if form_tb is not None and hasattr(form_tb, "set_compact"):
            form_tb.set_compact(not bool(maximized))

    def _on_about(self) -> None:
        QMessageBox.about(
            self,
            f"About {APP_NAME}",
            (
                f"<b>{APP_NAME}</b><br>"
                f"Cashier Edition<br><br>"
                f"Version {APP_VERSION}<br>"
                f"{COMPANY_NAME}"
            ),
        )

    def _on_find(self) -> None:
        QMessageBox.information(
            self,
            "Find",
            "Global search across trucks, descriptions, and amounts "
            "will be available in a future update.\n\n"
            "Use Browse or the page filters for now.",
        )

    def _on_register_save_help(self) -> None:
        from tahmeed.ui.cashier.register_save_help import show_register_save_help

        show_register_save_help(self)

    # ── Profile menu ────────────────────────────────────────────────────────────

    def _on_change_password(self) -> None:
        dlg = ChangePasswordDialog(parent=self)
        if dlg.exec() == QDialog.Accepted:
            asyncio.ensure_future(self._do_change_password(dlg.result_data))

    async def _do_change_password(self, data: dict) -> None:
        from tahmeed.services.auth import change_password
        try:
            ok = await change_password(
                self._user.username, data["current"], data["new"]
            )
        except Exception as exc:
            QMessageBox.critical(self, "Error", f"Failed to change password:\n{exc}")
            return
        if ok:
            QMessageBox.information(
                self, "Password Changed", "Your password has been updated."
            )
        else:
            QMessageBox.warning(
                self, "Incorrect Password",
                "Your current password is incorrect. Please try again.",
            )

    # ── Routing ───────────────────────────────────────────────────────────────────

    def _on_nav(self, key: str) -> None:
        self._sidebar.select(key)
        if key == "overview":
            self._stack.setCurrentIndex(0)
            self._overview.refresh()
        elif key == "table":
            self._stack.setCurrentIndex(1)
            # reload_settings also ensure_fresh_day_view — picks up deletes /
            # Drafts discard that left My painting stale rows.
            self._register.reload_settings()
        elif key == "form":
            self._stack.setCurrentIndex(2)
            self._form.reload_settings()
        elif key == "drafts":
            self._stack.setCurrentIndex(3)
            self._drafts_view.refresh()
        elif key == "saved":
            self._stack.setCurrentIndex(4)
            self._saved_view.refresh()
        elif key == "day_issues":
            self._stack.setCurrentIndex(5)
            target = getattr(self._register, "_current_date", None) or date.today()
            # Keep in-page date / scope / VALUE filter on tab return (e.g. Verify handoff).
            self._day_issues.on_page_shown(target)
        elif key == "rejected":
            self._stack.setCurrentIndex(6)
            self._rejected_view.refresh()
        elif key == "browse":
            self._stack.setCurrentIndex(7)
            self._browser.refresh()
        elif key == "trash":
            self._stack.setCurrentIndex(8)
            self._trash_view.refresh()
        elif key == "receipts":
            self._stack.setCurrentIndex(9)
            asyncio.ensure_future(self._receipts.refresh_all())
        elif self._sidebar.item_def(key) is not None:
            self._show_category(key)

    def _show_category(self, key: str) -> None:
        if key not in self._category_indices:
            d = self._sidebar.item_def(key)
            if d is None:
                return
            name, icon, label = d
            widget = self._mount_page(
                key,
                CashierCategoryView(
                    user=self._user,
                    category_key=key,
                    category_name=name,
                    icon_name=icon,
                    title=label,
                ),
            )
            self._category_indices[key] = self._stack.addWidget(widget)
        idx = self._category_indices[key]
        self._stack.setCurrentIndex(idx)
        self._stack.widget(idx).refresh()

    # ── Actions ───────────────────────────────────────────────────────────────

    def _on_go_to_date(self, d, term: str = "") -> None:
        self._on_nav("table")
        self._register.navigate_to_date(d, highlight_term=term, merged=True)

    def _on_go_to_tx(self, d, term: str, tx_id: str, view: str) -> None:
        """Browse row → its register day, on Merged (or Parked), that exact row."""
        self._on_nav("table")
        self._register.navigate_to_date(
            d,
            highlight_term=term,
            highlight_tx_id=tx_id,
            view_mode="parked" if view == "parked" else "merged",
        )

    def _on_go_to_upload(self, upload_id: str, primary_date=None) -> None:
        self._on_nav("table")
        self._register.navigate_to_upload(upload_id, primary_date)

    def _on_drafts_open_register(self, d: date) -> None:
        """Open My for the day; day cache also holds parked for the Parked tab."""
        self._on_nav("table")
        self._register.navigate_to_date(
            d, merged=False, view_mode="my", announce_parked=True
        )

    def _on_saved_open_merged(self, d: date) -> None:
        self._on_nav("table")
        self._register.navigate_to_date(d, merged=True)

    def _apply_draft_badges(self, count: int) -> None:
        """Sidebar Saved/Drafts + ribbon Submit share the unsubmitted draft count."""
        n = max(0, int(count or 0))
        if hasattr(self._sidebar, "set_drafts_badge"):
            self._sidebar.set_drafts_badge(n)
        if hasattr(self._sidebar, "set_saved_badge"):
            self._sidebar.set_saved_badge(n)
        if hasattr(self, "_table_page") and hasattr(self._table_page, "set_submit_badge"):
            self._table_page.set_submit_badge(n)

    def _note_submitted_drafts(self, updated: int) -> None:
        """Submit finished — recount day badges (updated is expense lines)."""
        from tahmeed.ui.async_utils import schedule_coro

        self._skip_draft_recount = True
        schedule_coro(self._refresh_draft_badge())

    def _on_register_drafts_changed(self) -> None:
        if getattr(self, "_skip_draft_recount", False):
            self._skip_draft_recount = False
            return
        from tahmeed.ui.async_utils import schedule_coro

        schedule_coro(self._refresh_draft_badge())

    def _on_drafts_data_changed(self, day=None) -> None:
        """Keep Drafts + Saved + badges + open register aligned after discard/submit."""
        from tahmeed.ui.async_utils import schedule_coro

        if getattr(self, "_skip_draft_recount", False):
            self._skip_draft_recount = False
        else:
            schedule_coro(self._refresh_draft_badge())
        # Drop ghost rows on the Daily Register when that day was discarded/submitted.
        self._register.invalidate_after_server_draft_change(day)
        # Refresh the sibling inbox so discard/submit stays in sync.
        if self._stack.currentWidget() is not self._drafts_view:
            self._drafts_view.refresh()
        if self._stack.currentWidget() is not self._saved_view:
            self._saved_view.refresh()

    async def _refresh_draft_badge(self) -> None:
        try:
            count = await fetch_draft_badge_count(self._user, all_cashiers=False)
        except Exception:
            count = 0
        self._apply_draft_badges(count)

    def _on_day_issues_badge(self, count: int) -> None:
        if hasattr(self._sidebar, "set_day_issues_badge"):
            self._sidebar.set_day_issues_badge(count)

    def _on_trash_badge(self, count: int) -> None:
        if hasattr(self._sidebar, "set_trash_badge"):
            self._sidebar.set_trash_badge(count)

    async def _refresh_trash_badge(self) -> None:
        from tahmeed.services.cashier_service import count_cashier_trash

        try:
            count = await count_cashier_trash()
        except Exception:
            count = 0
        self._on_trash_badge(count)

    def _on_trash_open_register(self, d, mode: str = "my") -> None:
        """After Trash restore: open Daily Register on the reconciled date."""
        self._on_nav("table")
        view = "parked" if mode == "parked" else "my"
        self._register.navigate_to_date(d, merged=False, view_mode=view)

    def _on_register_trash_changed(self) -> None:
        from tahmeed.ui.async_utils import schedule_coro

        schedule_coro(self._refresh_trash_badge())
        # Refresh trash page if it's currently visible (stack index 8).
        if self._stack.currentIndex() == 8:
            self._trash_view.refresh()

    def _day_issues_page_visible(self) -> bool:
        # Saved sits at index 4; Day Issues is the next page. Compare the
        # widget so a saved-page insert cannot make every tab return rescan.
        return self._stack.currentWidget() is self._day_issues

    def _schedule_day_issues_badge_refresh(self) -> None:
        self._day_issues_badge_timer.start()

    def _run_debounced_day_issues_badge(self) -> None:
        from tahmeed.ui.async_utils import schedule_coro
        schedule_coro(self._refresh_day_issues_badge())

    def _on_day_issues_data_changed(self) -> None:
        """Save/draft changes — mark Day Issues dirty; badge only if page hidden."""
        visible = self._day_issues_page_visible()
        self._day_issues.on_register_source_changed(visible=visible)
        if not visible:
            self._schedule_day_issues_badge_refresh()

    async def _refresh_day_issues_badge(self) -> None:
        from tahmeed.services.day_issues_service import count_day_issues

        # When Day Issues is open, badge comes from issues_changed — skip duplicate collect.
        if self._day_issues_page_visible():
            return
        target = getattr(self._register, "_current_date", None) or date.today()
        try:
            replace_txs, extra_txs = self._register.day_issues_row_source(target)
            count = await count_day_issues(
                target,
                transactions=replace_txs,
                extra_transactions=extra_txs,
                cashier_id=self._user._id,
            )
        except Exception:
            count = 0
        self._on_day_issues_badge(count)

    def _on_day_issues_source_changed(self) -> None:
        visible = self._day_issues_page_visible()
        self._day_issues.on_register_source_changed(visible=visible)
        if not visible:
            self._schedule_day_issues_badge_refresh()

    def _on_open_day_issues(self, target=None) -> None:
        self._sidebar.select("day_issues")
        self._stack.setCurrentIndex(5)
        day = target
        if day is None:
            day = getattr(self._register, "_current_date", None) or date.today()
        self._day_issues.open_for_date(day)

    def _on_day_issues_open_register(self, d: date) -> None:
        self._on_nav("table")
        self._register.navigate_to_date(d, merged=True)

    # ── Load categories ───────────────────────────────────────────────────────────

    async def _load_categories(self) -> None:
        try:
            cats = await get_payment_target_categories()
            self._register.update_categories(cats)
            self._form.update_categories(cats)
            self._overview.refresh()
        except Exception:
            pass
        try:
            from tahmeed.services.people_service import get_people_names
            names = await get_people_names()
            self._register.update_people(names)
            self._form.update_people(names)
        except Exception:
            pass
        try:
            from tahmeed.services.payee_service import get_payee_names
            self._register.update_payees(await get_payee_names())
        except Exception:
            pass
