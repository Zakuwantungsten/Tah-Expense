"""AccountantDashboard — Separate Expenses widgets (ASK 8).

Covers all eight views under the SEPARATE EXPENSES sidebar section:
  TollPlazaWidget      — import from Dot Com Zambia xlsx/csv, dedup by Receipt No
  ParkingCongoWidget   — import from Congo transporter ledger, dedup by Serial
  CongoExpensesWidget  — Excel import (last sheet), upload browse + detail view
  AhmedKimviWidget     — Excel import (last sheet), upload browse + detail view
  ZambiaParkingWidget  — weekly statement import, upload browse + detail view
  AfritrackWidget      — placeholder stub
  ThirdPartyWidget     — placeholder stub
  ComesaWidget         — placeholder stub
"""

from __future__ import annotations

import asyncio
import csv
import io
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from tahmeed.services.excel_dates import format_excel_date, parse_excel_date
from tahmeed.ui.accountant.date_filters import (
    add_from_to_editors, read_from_to, sync_from_to, clear_list_filters,
)
from tahmeed.ui.widgets.loading_overlay import LoadingOverlay
from tahmeed.ui.accountant.feed_sort_helpers import (
    TOLL_DETAIL_SORT, PARKING_CONGO_DETAIL_SORT, KIMVI_SORT, CONGO_SORT,
    ZAMBIA_PARKING_SORT, AFRITRACK_DETAIL_SORT, RAHNTECH_SORT,
    COMESA_SORT, THIRD_PARTY_SORT, wire_feed_table_sort, sort_kw, reset_feed_sort,
    clear_upload_detail_filters,
)

import qtawesome as qta

from PySide6.QtCore import Qt, QSize, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QDragEnterEvent, QDropEvent, QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QSizePolicy,
    QStackedWidget, QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout,
    QWidget, QDateEdit,
)

from tahmeed.ui.widgets.column_persistence import bind_column_width_persistence
from tahmeed.ui.accountant.feed_upload_actions import upload_browse_headers
from tahmeed.ui.widgets.export_paging import EXPORT_PAGE_SIZE, fetch_all_pages
from tahmeed.ui.widgets.export_runner import (
    ExportProgressTracker,
    attach_export_overlay,
    export_file_ready,
    fetch_records_with_progress,
    hide_export_busy,
    normalize_xlsx_path,
    notify_export_error,
    notify_export_info,
    pick_export_path,
    run_export_write,
    show_export_busy,
)
from tahmeed.ui.widgets.split_export_button import make_export_menu_btn
from tahmeed.ui.widgets.popup_styles import apply_light_menu

# ── openpyxl (optional — fallback to csv-only if missing) ──────────────────────
try:
    import openpyxl
    _HAS_OPENPYXL = True
except ImportError:
    _HAS_OPENPYXL = False

# ── Design tokens (match dashboard palette) ────────────────────────────────────
_WHITE   = "#FFFFFF"
_BG      = "#F4F6F8"
_BORDER  = "#E5E7EB"
_BLUE    = "#0077C5"
_BLUE_L  = "#E8F4FD"
_GREEN   = "#16A34A"
_GREEN_L = "#DCFCE7"
_AMBER   = "#D97706"
_AMBER_L = "#FEF3C7"
_RED     = "#DC2626"
_RED_L   = "#FEE2E2"
_T1      = "#111827"
_T2      = "#6B7280"
_TM      = "#9CA3AF"
_HDR_BG  = "#F1F5F9"
_ALT_ROW = "#F9FAFB"
_NAVY    = "#1B2B4B"

_PAGE_SIZES = [25, 50, 100]
# Compact density — QuickBooks-like; shared by manage / Day Issues / feeds.
# Daily Register Table (excel_grid) does not use these tokens.
_ROW_H      = 24
_HDR_H      = 22
_CELL_FONT_PT = 10  # point size via QFont.setPointSize
_ROW_EVEN   = "#FFFFFF"
_ROW_ODD    = "#F1F5F9"   # slate-100 — manual stripe (readable on all row types)
_CREDIT_ROW_BG = "#E6F4EC"  # soft mint for money-in / credit rows
_CREDIT_FG       = "#047857"

# ── Afritrack / QuickBooks-inspired palette (used only for AfritrackWidget) ───
_QB_HDR_BG   = "#EFF6FF"   # very light blue header
_QB_HDR_FG   = "#1E3A5F"   # dark navy header text
_QB_FORM_BG  = "#EFF6FF"   # formula-cell background
_QB_FORM_FG  = "#1D4ED8"   # formula-cell text (blue)
_QB_VNEG_BG  = "#FEF2F2"   # negative variance background
_QB_VNEG_FG  = "#DC2626"   # negative variance text
_QB_VPOS_FG  = "#15803D"   # positive variance text
_QB_VZRO_FG  = "#9CA3AF"   # zero variance text
_QB_SEL_BG   = "#DBEAFE"   # selection highlight
_QB_SEL_FG   = "#1E3A5F"   # selection text
_QB_FOOT_BG  = "#F8FAFC"   # footer background
_QB_BOLD_FG  = "#0F172A"   # bold row text
_QB_RED_DARK = "#B91C1C"   # red totals text
_QB_RED_BG   = "#FEF2F2"   # red totals background


# ═══════════════════════════════════════════════════════════════════════════════
#  Primitive helpers
# ═══════════════════════════════════════════════════════════════════════════════

def _lbl(text: str = "", size: int = 13, weight: int = 400,
         color: str = _T1) -> QLabel:
    w = QLabel(text)
    w.setStyleSheet(
        f"color:{color};font-size:{size}px;font-weight:{weight};"
        "font-family:'Segoe UI';background:transparent;"
    )
    return w


def _btn(text: str, icon: str = "", primary: bool = True,
         danger: bool = False, height: int = 34) -> QPushButton:
    b = QPushButton(f"  {text}" if icon else text)
    b.setCursor(Qt.PointingHandCursor)
    b.setFixedHeight(height)
    if icon:
        try:
            b.setIcon(qta.icon(icon, color="#FFFFFF" if (primary or danger) else _T1))
            b.setIconSize(QSize(16, 16))
        except Exception:
            pass
    if danger:
        ss = (f"QPushButton{{background:{_RED};color:#FFF;border:none;border-radius:5px;"
              f"font-size:12px;font-weight:600;font-family:'Segoe UI';padding:0 14px;}}"
              f"QPushButton:hover{{background:#B91C1C;}}"
              f"QPushButton:disabled{{background:#FCA5A5;}}")
    elif primary:
        ss = (f"QPushButton{{background:{_BLUE};color:#FFF;border:none;border-radius:5px;"
              f"font-size:12px;font-weight:600;font-family:'Segoe UI';padding:0 14px;}}"
              f"QPushButton:hover{{background:#005EA3;}}"
              f"QPushButton:disabled{{background:#93C5FD;}}")
    else:
        ss = (f"QPushButton{{background:{_WHITE};color:{_T1};border:1px solid {_BORDER};"
              f"border-radius:5px;font-size:12px;font-family:'Segoe UI';padding:0 14px;}}"
              f"QPushButton:hover{{background:{_BG};}}"
              f"QPushButton:disabled{{color:{_TM};}}")
    b.setStyleSheet(ss)
    return b


def _input_ss() -> str:
    from tahmeed.ui.widgets.combo_styles import with_combo_popup
    return with_combo_popup(
        f"QLineEdit,QComboBox,QDateEdit{{border:1px solid {_BORDER};border-radius:5px;"
        f"background:{_WHITE};color:{_T1};font-size:12px;"
        f"font-family:'Segoe UI';padding:0 8px;"
        f"min-height:32px;max-height:32px;}}"
        f"QLineEdit:focus,QComboBox:focus,QDateEdit:focus{{border-color:{_BLUE};}}"
        "QComboBox::drop-down{border:none;width:20px;}"
    )


def _hsep() -> QFrame:
    f = QFrame()
    f.setFrameShape(QFrame.HLine)
    f.setFixedHeight(1)
    f.setStyleSheet(f"background:{_BORDER};")
    return f


def _card(widget: QWidget) -> QFrame:
    f = QFrame()
    f.setStyleSheet(
        f"QFrame{{background:{_WHITE};border:1px solid {_BORDER};"
        f"border-radius:6px;}}"
    )
    vl = QVBoxLayout(f)
    vl.setContentsMargins(0, 0, 0, 0)
    vl.setSpacing(0)
    vl.addWidget(widget)
    return f


def _table_style() -> str:
    return (
        f"QTableWidget{{background:{_WHITE};gridline-color:{_BORDER};"
        f"border:none;font-size:{_CELL_FONT_PT}pt;font-family:'Segoe UI';}}"
        f"QTableWidget::item{{padding:1px 6px;color:{_T1};}}"
        f"QTableWidget::item:selected{{background:{_BLUE_L};color:{_T1};}}"
        f"QHeaderView::section{{background:{_HDR_BG};color:{_T2};"
        f"font-size:9px;font-weight:600;font-family:'Segoe UI';"
        f"border:none;border-bottom:1px solid {_BORDER};"
        f"padding:0 6px;height:{_HDR_H}px;}}"
        "QScrollBar:vertical{width:8px;background:transparent;}"
        f"QScrollBar::handle:vertical{{background:#D1D5DB;border-radius:4px;}}"
    )


def _table_cell_font(*, bold: bool = False, italic: bool = False) -> QFont:
    """Uniform cell font in points (matches ``_table_style``)."""
    f = QFont("Segoe UI")
    f.setPointSize(_CELL_FONT_PT)
    f.setBold(bold)
    f.setItalic(italic)
    return f


def _stripe_bg(row_idx: int) -> str:
    return _ROW_ODD if row_idx % 2 else _ROW_EVEN


def _apply_row_bg(t: QTableWidget, row: int, bg: str) -> None:
    for col in range(t.columnCount()):
        item = t.item(row, col)
        if item:
            item.setBackground(QColor(bg))


def _finish_table_row(
    t: QTableWidget, row: int, bg: str | None = None,
) -> None:
    """Apply stripe (or custom) background and compact row height."""
    _apply_row_bg(t, row, bg if bg else _stripe_bg(row))
    t.setRowHeight(row, _ROW_H)


def _make_table(headers: List[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setAlternatingRowColors(False)
    t.verticalHeader().setVisible(False)
    t.verticalHeader().setDefaultSectionSize(_ROW_H)
    t.horizontalHeader().setStretchLastSection(True)
    t.setStyleSheet(_table_style())
    return t


def _bind_feed_columns(table: QTableWidget, key: str) -> None:
    """Auto-fit columns on first visit, then remember the user's widths."""
    hdr = table.horizontalHeader()
    hdr.setStretchLastSection(False)
    hdr.setMinimumSectionSize(40)
    defaults = [max(table.columnWidth(i), 72) for i in range(table.columnCount())]
    bind_column_width_persistence(
        table, f"sep_{key}", defaults, auto_fit_if_unset=True,
    )


class _UploadBrowseChromeMixin:
    """Checkbox + Action column for upload browse tables.

    Bulk delete is driven by the feed ribbon ENTRY → Delete button.
    Host must define ``upload_clicked``, ``delete_clicked``, ``bulk_delete_clicked``,
    ``self._uploads``, and ``self._table``.
    """

    _col_chk = 0

    def _action_col(self) -> int:
        return max(0, self._table.columnCount() - 1)

    def summary_widget(self) -> QWidget | None:
        """Browse totals parked on the ribbon far-right (Congo-style slot)."""
        return getattr(self, "_chrome_summary_widget", None)

    def _park_browse_totals(self, totals: QWidget) -> None:
        """Keep totals for updates, but show them on the ribbon — not in-tab."""
        totals.setAttribute(Qt.WA_NativeWindow, False)
        # Own under this page so ribbon clear never leaves a parentless HWND.
        if totals.parentWidget() is None:
            stash = getattr(self, "_chrome_stash_host", None)
            if stash is None:
                stash = QWidget(self)
                stash.hide()
                stash.setAttribute(Qt.WA_NativeWindow, False)
                self._chrome_stash_host = stash
            totals.setParent(stash)
            totals.hide()
        self._totals = totals
        self._chrome_summary_widget = totals

    def _add_upload_browse_toolbar(self, layout: QVBoxLayout) -> None:
        from tahmeed.ui.accountant.feed_upload_actions import make_upload_browse_toolbar

        bar = make_upload_browse_toolbar(
            on_select_all=lambda: self._set_all_upload_checks(True),
            on_clear=lambda: self._set_all_upload_checks(False),
        )
        layout.addWidget(bar)
        self._table.itemChanged.connect(self._on_upload_check_changed)

    def _finish_upload_browse_columns(self) -> None:
        """Pin checkbox / Action widths after autofit."""
        hdr = self._table.horizontalHeader()
        hdr.setSectionResizeMode(self._col_chk, QHeaderView.Fixed)
        self._table.setColumnWidth(self._col_chk, 36)
        action = self._action_col()
        hdr.setSectionResizeMode(action, QHeaderView.Fixed)
        self._table.setColumnWidth(action, 72)

    def _put_upload_row_chrome(self, row: int) -> None:
        from tahmeed.ui.accountant.feed_upload_actions import (
            make_upload_check_item,
            make_upload_delete_button,
        )

        self._table.blockSignals(True)
        try:
            self._table.setItem(row, self._col_chk, make_upload_check_item())
        finally:
            self._table.blockSignals(False)
        btn = make_upload_delete_button(
            lambda r=row: self._emit_row_delete(r)
        )
        self._table.setCellWidget(row, self._action_col(), btn)

    def _selected_uploads(self) -> List[dict]:
        out: List[dict] = []
        for r, up in enumerate(self._uploads):
            item = self._table.item(r, self._col_chk)
            if item is not None and item.checkState() == Qt.Checked:
                out.append(up)
        return out

    def _set_all_upload_checks(self, checked: bool) -> None:
        state = Qt.Checked if checked else Qt.Unchecked
        self._table.blockSignals(True)
        try:
            for r in range(self._table.rowCount()):
                item = self._table.item(r, self._col_chk)
                if item is not None:
                    item.setCheckState(state)
        finally:
            self._table.blockSignals(False)
        self._sync_bulk_delete_btn()

    def _on_upload_check_changed(self, item: QTableWidgetItem) -> None:
        if item is not None and item.column() == self._col_chk:
            self._sync_bulk_delete_btn()

    def _sync_bulk_delete_btn(self) -> None:
        """Refresh ribbon Delete enablement + pin chk / Action columns."""
        w = self
        while w is not None:
            if hasattr(w, "_sync_ribbon_upload_delete"):
                w._sync_ribbon_upload_delete()
                break
            w = w.parent()
        # Keep chk / Action pinned after autofit on first data load.
        if getattr(self, "_table", None) is not None and self._table.columnCount() > 1:
            self._finish_upload_browse_columns()

    def _emit_row_delete(self, row: int) -> None:
        if 0 <= row < len(self._uploads):
            self.delete_clicked.emit(self._uploads[row])

    def _emit_bulk_delete(self) -> None:
        docs = self._selected_uploads()
        if docs:
            self.bulk_delete_clicked.emit(docs)

    def _on_browse_cell_clicked(self, row: int, col: int) -> None:
        if col in (self._col_chk, self._action_col()):
            return
        if 0 <= row < len(self._uploads):
            self.upload_clicked.emit(self._uploads[row])


def _start_bulk_upload_delete(
    parent: QWidget,
    uploads: List[dict],
    *,
    feed_slug: str,
    on_done: Callable[[], None],
) -> None:
    """Confirm + soft-delete many uploads with a single Undo."""
    from tahmeed.ui.accountant.feed_upload_actions import (
        confirm_move_uploads_to_trash,
        soft_delete_uploads_with_undo,
    )

    docs = [u for u in (uploads or []) if str(u.get("_id") or "").strip()]
    if not docs:
        return
    records = sum(int(u.get("record_count", 0) or 0) for u in docs)
    if not confirm_move_uploads_to_trash(
        parent, upload_count=len(docs), record_count=records
    ):
        return
    from tahmeed.ui.async_utils import schedule_coro

    schedule_coro(
        soft_delete_uploads_with_undo(
            parent,
            feed_slug=feed_slug,
            uploads=docs,
            on_done=on_done,
        )
    )


def _export_num(val):
    """Best-effort numeric cell for Excel (None when blank)."""
    if val is None or val == "" or val == "—":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return val


def _export_menu_btn(on_filtered, on_all, *, parent=None, height: int = 32) -> QToolButton:
    """Split Export button: main click = filtered+sorted, menu also has Export All."""
    return make_export_menu_btn(
        on_filtered,
        on_all,
        parent=parent,
        height=height,
        btn_tip=(
            "Export Filtered — current search, date filters, and column sort.\n"
            "Use the ▾ menu for Export All (year/month only, no search or date range)."
        ),
        filtered_tip="Export rows matching the current filters and sort order.",
        all_tip=(
            "Export every record in the current year/month (ignores search and From/To)."
        ),
    )


async def _fetch_export_pages(fetch, *, page: int = EXPORT_PAGE_SIZE) -> List[dict]:
    """Walk a (limit, skip) fetch until exhausted."""
    return await fetch_all_pages(fetch, page_size=page)


def _write_feed_xlsx(
    path: str,
    *,
    title: str,
    headers: List[str],
    rows: List[list],
    subtitle: str = "",
    progress_cb: Optional[Callable[[int, str], None]] = None,
) -> None:
    if not _HAS_OPENPYXL:
        raise RuntimeError("openpyxl is required for Excel export.")
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    from tahmeed.ui.widgets.export_runner import FAST_STYLE_ROW_LIMIT, PROGRESS_EVERY

    wb = Workbook()
    ws = wb.active
    ws.title = title[:31] or "Export"

    navy = Font(name="Segoe UI", bold=True, size=14, color="1B2B4B")
    sub_font = Font(name="Segoe UI", bold=True, size=11, color="374151")
    hdr_font = Font(name="Segoe UI", bold=True, size=10, color="6B7280")
    body_font = Font(name="Segoe UI", size=10)
    grey = PatternFill("solid", fgColor="F1F5F9")
    alt = PatternFill("solid", fgColor="F9FAFB")
    thin = Border(bottom=Side(style="thin", color="E5E7EB"))
    center = Alignment(horizontal="center", vertical="center")

    last_col = get_column_letter(max(len(headers), 1))
    ws.merge_cells(f"A1:{last_col}1")
    ws["A1"] = "TAHMEED COACH TZ LTD"
    ws["A1"].font = navy
    ws["A1"].alignment = center
    ws.merge_cells(f"A2:{last_col}2")
    ws["A2"] = subtitle or title
    ws["A2"].font = sub_font
    ws["A2"].alignment = center
    ws.append([])
    ws.append(headers)
    for cell in ws[ws.max_row]:
        cell.font = hdr_font
        cell.fill = grey
        cell.alignment = center
        cell.border = thin

    fast = len(rows) >= FAST_STYLE_ROW_LIMIT
    total = len(rows)
    for i, row in enumerate(rows):
        ws.append(list(row))
        if not fast:
            fill = alt if i % 2 else None
            for cell in ws[ws.max_row]:
                cell.font = body_font
                cell.alignment = Alignment(vertical="center")
                if fill:
                    cell.fill = fill
        if progress_cb and ((i + 1) % PROGRESS_EVERY == 0 or i + 1 == total):
            progress_cb(i + 1, "Writing rows")

    for idx, header in enumerate(headers, 1):
        sample = [str(header)]
        for row in rows[:80]:
            if idx - 1 < len(row) and row[idx - 1] is not None:
                sample.append(str(row[idx - 1]))
        width = min(max(max(len(s) for s in sample) + 2, 10), 42)
        ws.column_dimensions[get_column_letter(idx)].width = width

    if progress_cb:
        progress_cb(total, "Saving file")
    wb.save(path)



def _show_widget_loading(widget: QWidget, message: str) -> None:
    """Show branded overlay on any separate-expense tab/browse widget."""
    overlay = getattr(widget, "_loading_overlay", None)
    if not isinstance(overlay, LoadingOverlay):
        overlay = LoadingOverlay(widget, message)
        widget._loading_overlay = overlay  # type: ignore[attr-defined]
    overlay.show_loading(message)


def _hide_widget_loading(widget: QWidget) -> None:
    overlay = getattr(widget, "_loading_overlay", None)
    if isinstance(overlay, LoadingOverlay):
        overlay.hide_loading()


class _FeedExportMixin:
    """Filtered / All Excel export for Separate Expenses feed tables."""

    _export_title = "Export"
    _export_filename = "export"
    _export_headers: List[str] = []
    _export_row_fn: Callable[[dict], list] = staticmethod(lambda rec: list(rec.values()))


    def _begin_feed_loading(self, message: str | None = None) -> None:
        title = getattr(self, "_export_title", None) or "records"
        msg = message or f"Loading {title}…"
        _show_widget_loading(self, msg)  # type: ignore[arg-type]

    def _end_feed_loading(self) -> None:
        _hide_widget_loading(self)  # type: ignore[arg-type]

    def _on_export_filtered(self) -> None:
        if getattr(self, "_export_in_flight", False):
            return
        asyncio.ensure_future(self._run_export(all_records=False))

    def _on_export_all(self) -> None:
        if getattr(self, "_export_in_flight", False):
            return
        asyncio.ensure_future(self._run_export(all_records=True))

    def _add_export_btn(self, layout, *, height: int = 32) -> None:
        layout.addWidget(_export_menu_btn(
            self._on_export_filtered, self._on_export_all, parent=self, height=height,
        ))

    async def _run_export(self, *, all_records: bool) -> None:
        if getattr(self, "_export_in_flight", False):
            return
        if not _HAS_OPENPYXL:
            await notify_export_error(
                self, "Missing Dependency",
                "openpyxl is required for Excel export.\n\nRun: pip install openpyxl",
            )
            return

        self._export_in_flight = True
        overlay = attach_export_overlay(self)
        tracker = ExportProgressTracker(overlay)
        scope = "All" if all_records else "Filtered"
        try:
            show_export_busy(overlay, f"Loading {scope.lower()} records…", maximum=0)
            try:
                recs = await fetch_records_with_progress(
                    overlay,
                    lambda *, limit, skip: self._fetch_export_page(
                        all_records=all_records, limit=limit, skip=skip,
                    ),
                    phase=f"Loading {scope.lower()} records",
                    count_fn=lambda: self._count_export_records(
                        all_records=all_records,
                    ),
                    tracker=tracker,
                )
            except Exception as exc:
                await notify_export_error(self, "Export Error", str(exc))
                return
            finally:
                hide_export_busy(self)

            if not recs:
                await notify_export_info(
                    self, "Export", "No records to export for the selected scope.",
                )
                return

            default = f"{self._export_filename}_{scope}.xlsx"
            if getattr(self, "_export_kind", "") == "upload":
                upload_doc = getattr(self, "_upload_doc", None) or {}
                source = str(upload_doc.get("source_filename") or "").strip()
                if source:
                    stem = Path(source).stem
                    default = f"{stem}_{scope}.xlsx"
            path = await pick_export_path(
                self, f"Export {self._export_title}", default,
            )
            if not path:
                return
            path = normalize_xlsx_path(path)

            headers = list(self._export_headers)
            row_fn = self._export_row_fn
            title = self._export_title
            subtitle = (
                f"{self._export_title} — {scope}  •  "
                f"{datetime.now().strftime('%d %b %Y  %H:%M')}  •  {len(recs):,} rows"
            )
            total = len(recs)

            def _write(progress_cb) -> None:
                rows = [row_fn(rec) for rec in recs]
                _write_feed_xlsx(
                    path,
                    title=title,
                    headers=headers,
                    rows=rows,
                    subtitle=subtitle,
                    progress_cb=progress_cb,
                )

            try:
                show_export_busy(overlay, "Writing Excel…", maximum=0)
                await run_export_write(
                    overlay, total, _write, phase="Writing Excel", tracker=tracker,
                )
            except Exception as exc:
                await notify_export_error(self, "Export Error", str(exc))
                return
            finally:
                hide_export_busy(self)

            if not export_file_ready(path):
                await notify_export_error(
                    self, "Export Error",
                    f"The file could not be saved:\n{path}",
                )
                return

            await notify_export_info(
                self, "Export Complete",
                f"Saved {len(recs):,} row(s) to:\n{path}",
            )
        finally:
            hide_export_busy(self)
            self._export_in_flight = False

    def _export_count_fn_name(self) -> str:
        fn_name = getattr(self, "_export_svc", "") or ""
        if fn_name.startswith("get_"):
            return "count_" + fn_name[4:]
        return ""

    async def _count_export_records(self, *, all_records: bool) -> int:
        from tahmeed.services import accountant_service as svc

        count_name = self._export_count_fn_name()
        if not count_name:
            return 0
        fn = getattr(svc, count_name, None)
        if fn is None:
            return 0
        kind = getattr(self, "_export_kind", "year_month")
        search = "" if all_records else getattr(self, "_search", "")

        if kind == "year_month":
            date_kw = {} if all_records else self._date_kw()
            extra: dict = {}
            if hasattr(self, "_amount_filter_kw"):
                extra.update(self._amount_filter_kw())
            if hasattr(self, "_credit_only"):
                extra["credit_only"] = self._credit_only
            month = self._effective_month()
            return int(await fn(
                search, self._year, month, **date_kw, **extra,
            ) or 0)

        if kind == "upload":
            return int(await fn(self._upload_id, search) or 0)

        if kind == "deposits":
            date_kw = {} if all_records else self._date_kw()
            return int(await fn(search, **date_kw) or 0)

        if kind == "insurance":
            month = getattr(self, "_month", "")
            status = "" if all_records else getattr(self, "_status", "")
            feed = self._export_feed
            return int(await fn(feed, search, month, status) or 0)

        return 0

    async def _fetch_export_page(
        self, *, all_records: bool, limit: int, skip: int,
    ) -> List[dict]:
        from tahmeed.services import accountant_service as svc

        fn_name = getattr(self, "_export_svc", "") or ""
        if not fn_name:
            raise NotImplementedError(f"{type(self).__name__} is missing _export_svc")
        fn = getattr(svc, fn_name)
        kind = getattr(self, "_export_kind", "year_month")
        search = "" if all_records else getattr(self, "_search", "")
        sort = sort_kw(self._sort_state) if hasattr(self, "_sort_state") else {}

        if kind == "year_month":
            date_kw = {} if all_records else self._date_kw()
            extra: dict = {}
            if hasattr(self, "_amount_filter_kw"):
                extra.update(self._amount_filter_kw())
            if hasattr(self, "_credit_only"):
                extra["credit_only"] = self._credit_only
            month = self._effective_month()
            return await fn(
                search, self._year, month,
                limit=limit, skip=skip, **date_kw, **sort, **extra,
            )

        if kind == "upload":
            return await fn(self._upload_id, search, limit, skip, **sort)

        if kind == "deposits":
            date_kw = {} if all_records else self._date_kw()
            return await fn(search, limit=limit, skip=skip, **date_kw)

        if kind == "insurance":
            month = getattr(self, "_month", "")
            status = "" if all_records else getattr(self, "_status", "")
            feed = self._export_feed
            return await fn(feed, search, month, status, limit, skip, **sort)

        raise NotImplementedError(kind)

    async def _fetch_export_records(self, *, all_records: bool) -> List[dict]:
        async def fetch(*, limit, skip):
            return await self._fetch_export_page(
                all_records=all_records, limit=limit, skip=skip,
            )

        return await _fetch_export_pages(fetch)


def _cell(text: str, align: Qt.AlignmentFlag = Qt.AlignLeft | Qt.AlignVCenter,
          mono: bool = False, color: str = "") -> QTableWidgetItem:
    item = QTableWidgetItem(str(text) if text is not None else "—")
    item.setTextAlignment(align)
    if mono:
        f = QFont("Cascadia Code")
        f.setStyleHint(QFont.Monospace)
        f.setPointSize(_CELL_FONT_PT)
        item.setFont(f)
    else:
        item.setFont(_table_cell_font())
    if color:
        item.setForeground(QColor(color))
    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
    return item


def _fmt_date(dt) -> str:
    text = format_excel_date(dt, "%d %b %y", fallback="")
    return text if text else "—"


# Date column keys in generic ImportDialog feeds — serials must not stay as ints.
_IMPORT_DATE_KEYS = frozenset({
    "toll_date", "payment_date", "sales_date", "date",
})


def _fmt_num(v, prefix: str = "", decimals: int = 2) -> str:
    if v is None:
        return "—"
    try:
        return f"{prefix}{float(v):,.{decimals}f}"
    except Exception:
        return str(v)


def _kimvi_fmt_amount(amt: float) -> str:
    """Format signed USD — negative = money in, positive = money out."""
    if amt is None:
        return "—"
    try:
        v = float(amt)
    except (TypeError, ValueError):
        return str(amt)
    if v < 0:
        return f"({abs(v):,.0f})"
    return f"{v:,.0f}"


# ═══════════════════════════════════════════════════════════════════════════════
#  Shared page title + toolbar wrapper
# ═══════════════════════════════════════════════════════════════════════════════

class _PageHeader(QWidget):
    """Title row with optional right-aligned buttons."""

    def __init__(self, title: str, icon_name: str = "mdi.cash-multiple",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet("background:transparent;")
        hl = QHBoxLayout(self)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(10)

        try:
            icon_lbl = QLabel()
            icon_lbl.setPixmap(qta.icon(icon_name, color=_BLUE).pixmap(22, 22))
            icon_lbl.setFixedSize(22, 22)
            icon_lbl.setStyleSheet("background:transparent;")
            hl.addWidget(icon_lbl)
        except Exception:
            pass

        title_lbl = _lbl(title, size=18, weight=700)
        hl.addWidget(title_lbl)
        hl.addStretch()
        self._right = hl

    def add_right(self, widget: QWidget) -> None:
        self._right.addWidget(widget)


# ═══════════════════════════════════════════════════════════════════════════════
#  Pagination footer
# ═══════════════════════════════════════════════════════════════════════════════

class _PaginationBar(QWidget):
    page_changed = Signal(int)
    size_changed = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet("background:transparent;")
        self._page = 1
        self._total = 0
        self._page_size = 25

        hl = QHBoxLayout(self)
        hl.setContentsMargins(0, 4, 0, 4)
        hl.setSpacing(8)

        self._size_cb = QComboBox()
        self._size_cb.setFixedWidth(80)
        for s in _PAGE_SIZES:
            self._size_cb.addItem(f"Show {s}", s)
        self._size_cb.setStyleSheet(_input_ss())
        self._size_cb.currentIndexChanged.connect(self._on_size_change)
        hl.addWidget(self._size_cb)

        self._info_lbl = _lbl("", size=11, color=_T2)
        hl.addWidget(self._info_lbl)
        hl.addStretch()

        self._prev_btn = _btn("← Prev", primary=False, height=30)
        self._prev_btn.clicked.connect(self._prev)
        hl.addWidget(self._prev_btn)

        self._page_lbl = _lbl("Page 1 of 1", size=11, color=_T2)
        hl.addWidget(self._page_lbl)

        self._next_btn = _btn("Next →", primary=False, height=30)
        self._next_btn.clicked.connect(self._next)
        hl.addWidget(self._next_btn)

    def set_total(self, total: int, page_size: int, current_page: int) -> None:
        self._total = total
        self._page_size = page_size
        self._page = current_page
        pages = max(1, (total + page_size - 1) // page_size)
        self._page_lbl.setText(f"Page {current_page} of {pages}")
        self._info_lbl.setText(f"{total:,} records")
        self._prev_btn.setEnabled(current_page > 1)
        self._next_btn.setEnabled(current_page < pages)

    def _prev(self) -> None:
        if self._page > 1:
            self._page -= 1
            self.page_changed.emit(self._page)

    def _next(self) -> None:
        pages = max(1, (self._total + self._page_size - 1) // self._page_size)
        if self._page < pages:
            self._page += 1
            self.page_changed.emit(self._page)

    def _on_size_change(self, idx: int) -> None:
        self._page = 1
        self._page_size = self._size_cb.currentData()
        self.size_changed.emit(self._page_size)


# ═══════════════════════════════════════════════════════════════════════════════
#  Footer totals bar
# ═══════════════════════════════════════════════════════════════════════════════

class _TotalsBar(QFrame):
    def __init__(
        self,
        labels: List[Tuple[str, str]],
        parent: QWidget | None = None,
        *,
        chrome: bool = False,
    ) -> None:
        """labels = [(key, display_prefix), ...]  e.g. [("usd", "USD"), ("kwacha", "ZMW")]

        ``chrome=True`` parks a compact vertical stack on the ribbon far-right
        (same slot as Congo In/Out/Bal). In-tab grey strip is the default.
        """
        super().__init__(parent)
        self._chrome = chrome
        self._captions: Dict[str, str] = {k: (p or "") for k, p in labels}
        self._lbl_map: Dict[str, QLabel] = {}

        if chrome:
            self.setStyleSheet("QFrame{background:transparent;border:none;}")
            self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
            vl = QVBoxLayout(self)
            vl.setContentsMargins(8, 2, 4, 2)
            vl.setSpacing(2)
            for key, _prefix in labels:
                val = QLabel("—")
                val.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
                val.setStyleSheet(
                    f"color:{_T1};font-size:11px;font-weight:700;"
                    "font-family:'Segoe UI';background:transparent;padding:0;margin:0;"
                )
                self._lbl_map[key] = val
                vl.addWidget(val)
        else:
            self.setFixedHeight(38)
            self.setStyleSheet(
                f"QFrame{{background:{_HDR_BG};border-top:1px solid {_BORDER};"
                f"border-bottom-left-radius:6px;border-bottom-right-radius:6px;}}"
            )
            hl = QHBoxLayout(self)
            hl.setContentsMargins(16, 0, 16, 0)
            hl.setSpacing(32)

            for key, _prefix in labels:
                sub = QWidget()
                sub.setStyleSheet("background:transparent;")
                sub_hl = QHBoxLayout(sub)
                sub_hl.setContentsMargins(0, 0, 0, 0)
                sub_hl.setSpacing(4)
                sub_hl.addWidget(_lbl("TOTAL:", size=11, weight=600, color=_T2))
                val = _lbl("—", size=12, weight=700, color=_T1)
                sub_hl.addWidget(val)
                self._lbl_map[key] = val
                hl.addWidget(sub)
            hl.addStretch()

    def set_total(self, key: str, value: float, prefix: str = "") -> None:
        if key not in self._lbl_map:
            return
        num = _fmt_num(value, prefix=prefix)
        if self._chrome and not prefix:
            cap = self._captions.get(key, "")
            self._lbl_map[key].setText(f"{cap}{num}" if cap else num)
        else:
            self._lbl_map[key].setText(num)


# ═══════════════════════════════════════════════════════════════════════════════
#  Import Dialog — shared by TollPlaza / ParkingCongo / ZambiaParking
# ═══════════════════════════════════════════════════════════════════════════════

class _DropZone(QFrame):
    """Drag-and-drop file drop target."""
    file_dropped = Signal(str)
    files_dropped = Signal(list)  # list[str] — all local paths from a drop

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setMinimumHeight(100)
        self.setStyleSheet(
            f"QFrame{{border:2px dashed {_BORDER};border-radius:8px;"
            f"background:{_BG};}}"
            f"QFrame:hover{{border-color:{_BLUE};background:{_BLUE_L};}}"
        )
        vl = QVBoxLayout(self)
        vl.setAlignment(Qt.AlignCenter)
        try:
            icon_lbl = QLabel()
            icon_lbl.setPixmap(qta.icon("mdi.upload-outline", color=_TM).pixmap(32, 32))
            icon_lbl.setAlignment(Qt.AlignCenter)
            icon_lbl.setStyleSheet("background:transparent;border:none;")
            vl.addWidget(icon_lbl)
        except Exception:
            pass
        vl.addWidget(_lbl("Drag & drop .xlsx or .csv here", size=13, color=_T2))
        self._path_lbl = _lbl("", size=11, color=_TM)
        self._path_lbl.setAlignment(Qt.AlignCenter)
        self._path_lbl.setWordWrap(True)
        vl.addWidget(self._path_lbl)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self.setStyleSheet(
                f"QFrame{{border:2px dashed {_BLUE};border-radius:8px;"
                f"background:{_BLUE_L};}}"
            )

    def dragLeaveEvent(self, event) -> None:
        self.setStyleSheet(
            f"QFrame{{border:2px dashed {_BORDER};border-radius:8px;"
            f"background:{_BG};}}"
            f"QFrame:hover{{border-color:{_BLUE};background:{_BLUE_L};}}"
        )

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [
            u.toLocalFile()
            for u in event.mimeData().urls()
            if u.isLocalFile() and u.toLocalFile()
        ]
        if paths:
            self.set_paths(paths)
            self.files_dropped.emit(paths)
            self.file_dropped.emit(paths[0])
        self.dragLeaveEvent(event)

    def set_path(self, path: str) -> None:
        self.set_paths([path] if path else [])

    def set_paths(self, paths: List[str]) -> None:
        clean = [str(p) for p in paths if str(p).strip()]
        if not clean:
            self._path_lbl.setText("")
            return
        if len(clean) == 1:
            self._path_lbl.setText(Path(clean[0]).name)
            return
        names = [Path(p).name for p in clean]
        shown = ", ".join(names[:3])
        extra = len(names) - 3
        if extra > 0:
            shown = f"{shown} (+{extra} more)"
        self._path_lbl.setText(f"{len(names)} files: {shown}")


def _hide_import_upload_chrome(
    drop: Optional[QWidget] = None,
    browse_row: Optional[QWidget] = None,
) -> None:
    """Hide drop zone + browse row once the preview is on screen."""
    if drop is not None:
        drop.hide()
    if browse_row is not None:
        browse_row.hide()


def _read_file_rows(
    path: str, header_row: int = 0
) -> Tuple[List[str], List[List[Any]]]:
    """Return (headers, data_rows) from an xlsx or csv file.

    header_row: 0-based index of the row containing column names.
    Rows before header_row are skipped entirely (e.g. title rows).
    """
    p = Path(path)
    if p.suffix.lower() in (".xlsx", ".xls") and _HAS_OPENPYXL:
        wb = openpyxl.load_workbook(path, data_only=True)
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
        if len(rows) <= header_row:
            return [], []
        headers = [str(c) if c is not None else "" for c in rows[header_row]]
        data = [
            [str(c) if c is not None else "" for c in r]
            for r in rows[header_row + 1:]
            if any(c is not None for c in r)
        ]
        return headers, data
    else:
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.reader(f)
            rows = list(reader)
        if len(rows) <= header_row:
            return [], []
        return rows[header_row], rows[header_row + 1:]


def _read_workbook_rows(path: str) -> List[List[Any]]:
    """Return every row from the active worksheet or CSV file."""
    p = Path(path)
    if p.suffix.lower() in (".xlsx", ".xls") and _HAS_OPENPYXL:
        wb = openpyxl.load_workbook(path, data_only=True)
        return list(wb.active.iter_rows(values_only=True))
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.reader(f))


def _detect_header_row(
    rows: List[List[Any]],
    col_map: Dict[str, List[str]],
    max_scan: int = 30,
) -> int:
    """Pick the row whose cells best match the expected import column headers."""
    best_idx = 0
    best_score = -1
    for i, row in enumerate(rows[:max_scan]):
        hdr_lower = {
            str(c).strip().lower()
            for c in row
            if c is not None and str(c).strip()
        }
        if not hdr_lower:
            continue
        score = sum(
            1 for cands in col_map.values()
            if any(c.lower() in hdr_lower for c in cands)
        )
        if score > best_score:
            best_score = score
            best_idx = i
    return best_idx


def _parse_rows_from_workbook(
    path: str,
    header_row: int,
    auto_header_row: bool,
    col_map: Dict[str, List[str]],
) -> Tuple[List[str], List[List[Any]]]:
    """Read a workbook and return (headers, data_rows)."""
    rows = _read_workbook_rows(path)
    if not rows:
        return [], []
    hdr_idx = _detect_header_row(rows, col_map) if auto_header_row else header_row
    if len(rows) <= hdr_idx:
        return [], []
    headers = [str(c) if c is not None else "" for c in rows[hdr_idx]]
    data = [
        [str(c) if c is not None else "" for c in r]
        for r in rows[hdr_idx + 1:]
        if any(c is not None and str(c).strip() for c in r)
    ]
    return headers, data


class ImportDialog(QDialog):
    """
    Generic file-import dialog.

    Parameters
    ----------
    feed_type       : str   "toll_plaza" | "parking_congo" | "zambia_parking"
    dedup_key       : str   column key used for duplicate detection
    preview_headers : list  column display names for the preview table
    col_map         : dict  maps expected_key → list of candidate header names
                            (case-insensitive, first match wins)
    save_fn         : coroutine  async fn(records: list[dict]) → int
    exist_fn        : coroutine  async fn(keys: list[str]) → set[str]
    header_row      : int   0-based row index of the column headers in the file
                            (default 0; use 1 for files with a title row above headers)
    auto_header_row : bool  scan the sheet to find the header row automatically
    template_title  : str   optional title row for downloadable template xlsx
    template_headers: list  column headers for downloadable template (enables button)
    template_filename: str  suggested filename for template download
    """

    imported = Signal(int)

    def __init__(
        self,
        feed_type: str,
        dedup_key: str,
        preview_headers: List[str],
        col_map: Dict[str, List[str]],
        save_fn,
        exist_fn,
        header_row: int = 0,
        auto_header_row: bool = False,
        template_title: str = "",
        template_headers: Optional[List[str]] = None,
        template_filename: str = "import_template.xlsx",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._feed_type       = feed_type
        self._dedup_key       = dedup_key
        self._preview_headers = preview_headers
        self._col_map         = col_map
        self._save_fn         = save_fn
        self._exist_fn        = exist_fn
        self._header_row      = header_row
        self._auto_header_row = auto_header_row
        self._template_title  = template_title
        self._template_headers = template_headers or []
        self._template_filename = template_filename

        # A fresh UUID tags every record from this import session so we can
        # later group/browse records by upload batch.
        self._upload_id:      str = str(uuid.uuid4())
        self._source_filename: str = ""

        self._raw_headers: List[str] = []
        self._all_rows:    List[dict] = []
        self._new_rows:    List[dict] = []
        self._busy = False

        self.setWindowTitle(f"Import — {feed_type.replace('_', ' ').title()}")
        self.setMinimumWidth(680)
        self.setStyleSheet(f"background:{_WHITE};")
        self._build()

    def _build(self) -> None:
        vl = QVBoxLayout(self)
        vl.setSpacing(12)
        vl.setContentsMargins(20, 20, 20, 20)

        # Drop zone
        self._drop = _DropZone()
        self._drop.file_dropped.connect(self._on_file)
        vl.addWidget(self._drop)

        # Browse + optional template download
        self._browse_row = QWidget()
        self._browse_row.setStyleSheet("background:transparent;")
        brl = QHBoxLayout(self._browse_row)
        brl.setContentsMargins(0, 0, 0, 0)
        brl.setSpacing(8)
        if self._template_headers:
            self._tmpl_btn = _btn("Download Template", "mdi.download-outline", primary=False)
            self._tmpl_btn.clicked.connect(self._download_template)
            brl.addWidget(self._tmpl_btn)
        else:
            self._tmpl_btn = None
        self._browse_btn = _btn("Browse File", "mdi.folder-open-outline", primary=False)
        self._browse_btn.clicked.connect(self._browse)
        brl.addStretch()
        brl.addWidget(self._browse_btn)
        vl.addWidget(self._browse_row)

        # Stats row
        self._stats_lbl = _lbl("No file loaded.", size=12, color=_T2)
        vl.addWidget(self._stats_lbl)

        vl.addWidget(_hsep())

        # Preview table
        preview_title = _lbl("Preview (first 10 rows)", size=12, weight=600)
        vl.addWidget(preview_title)

        self._preview_tbl = _make_table(self._preview_headers)
        self._preview_tbl.setMinimumHeight(200)
        vl.addWidget(self._preview_tbl)

        vl.addWidget(_hsep())

        # Buttons
        btn_row = QWidget()
        btn_row.setStyleSheet("background:transparent;")
        bbl = QHBoxLayout(btn_row)
        bbl.setContentsMargins(0, 0, 0, 0)
        bbl.setSpacing(8)
        bbl.addStretch()

        self._cancel_btn = _btn("Cancel", primary=False)
        self._cancel_btn.clicked.connect(self.reject)
        bbl.addWidget(self._cancel_btn)

        self._import_btn = _btn("Import Records", "mdi.check-circle-outline")
        self._import_btn.setEnabled(False)
        self._import_btn.clicked.connect(self._do_import)
        bbl.addWidget(self._import_btn)

        vl.addWidget(btn_row)

        # Determinate #0077C5 bar for parse / save stages (tab overlays stay bar-free).
        self._loading = LoadingOverlay(self, "Reading file…", show_progress=True)

    def _set_busy(
        self,
        message: str,
        *,
        value: Optional[int] = None,
        maximum: int = 0,
    ) -> None:
        """Show a single overlay progress indicator; paint immediately."""
        self._busy = True
        self._stats_lbl.setText(message)
        self._browse_btn.setEnabled(False)
        if self._tmpl_btn is not None:
            self._tmpl_btn.setEnabled(False)
        self._import_btn.setEnabled(False)
        self._drop.setEnabled(False)
        if maximum <= 0 and value is None:
            self._loading.show_loading(message, maximum=0)
        else:
            self._loading.show_loading(
                message, value=value or 0, maximum=max(1, maximum),
            )
        from tahmeed.ui.async_utils import safe_process_events
        safe_process_events()

    def _update_busy(
        self,
        message: str,
        *,
        value: Optional[int] = None,
        maximum: Optional[int] = None,
    ) -> None:
        self._stats_lbl.setText(message)
        kwargs: dict = {}
        if maximum is not None:
            kwargs["maximum"] = maximum
        if value is not None:
            kwargs["value"] = value
        self._loading.show_loading(message, **kwargs)
        from tahmeed.ui.async_utils import safe_process_events
        safe_process_events()

    def _clear_busy(self, *, enable_import: bool = False) -> None:
        self._busy = False
        self._loading.hide_loading()
        self._browse_btn.setEnabled(True)
        if self._tmpl_btn is not None:
            self._tmpl_btn.setEnabled(True)
        self._drop.setEnabled(True)
        self._import_btn.setEnabled(enable_import)

    def _browse(self) -> None:
        if self._busy:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Open File", "", "Excel / CSV (*.xlsx *.xls *.csv)"
        )
        if path:
            self._drop.set_path(path)
            self._on_file(path)

    def _download_template(self) -> None:
        if not self._template_headers or self._busy:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Import Template",
            self._template_filename,
            "Excel Files (*.xlsx)",
        )
        if not path:
            return
        try:
            _write_xlsx_template(path, self._template_title, self._template_headers)
            QMessageBox.information(
                self, "Template Saved",
                f"Empty template saved to:\n{path}\n\n"
                "Fill in your data using the column headers shown, then import the file.",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Template Error", str(exc))

    def _on_file(self, path: str) -> None:
        """Kick off load after painting the busy UI (openpyxl blocks the thread)."""
        if self._busy:
            return
        self._source_filename = Path(path).name
        self._import_btn.setText("Import Records")
        self._preview_tbl.setRowCount(0)
        self._set_busy(f"Reading {self._source_filename}…")
        # Defer so the overlay paints before the blocking workbook read
        QTimer.singleShot(0, lambda: self._process_file(path))

    def _process_file(self, path: str) -> None:
        try:
            self._update_busy(
                f"Reading {self._source_filename}…", value=1, maximum=4,
            )
            if self._auto_header_row:
                headers, rows = _parse_rows_from_workbook(
                    path, self._header_row, True, self._col_map,
                )
            else:
                headers, rows = _read_file_rows(path, self._header_row)
        except Exception as exc:
            self._clear_busy()
            self._stats_lbl.setText(f"Error reading file: {exc}")
            return

        self._update_busy("Mapping columns…", value=2, maximum=4)
        self._raw_headers = headers
        hdr_lower = {h.strip().lower(): i for i, h in enumerate(headers)}

        def _find(candidates: List[str]) -> Optional[int]:
            for c in candidates:
                idx = hdr_lower.get(c.lower())
                if idx is not None:
                    return idx
            return None

        field_idxs: Dict[str, Optional[int]] = {
            key: _find(cands) for key, cands in self._col_map.items()
        }

        records: List[dict] = []
        total_rows = len(rows)
        for i, row in enumerate(rows):
            rec: dict = {
                "_raw": row,
                "feed_type":       self._feed_type,
                "upload_id":       self._upload_id,
                "source_filename": self._source_filename,
            }
            for key, idx in field_idxs.items():
                raw = row[idx].strip() if (idx is not None and idx < len(row)) else ""
                if key in _IMPORT_DATE_KEYS and raw:
                    parsed = parse_excel_date(raw)
                    rec[key] = (
                        format_excel_date(parsed, "%d %b %Y")
                        if parsed is not None
                        else raw
                    )
                else:
                    rec[key] = raw
            records.append(rec)
            if total_rows and (i % 200 == 0 or i + 1 == total_rows):
                # Stay on stage 2–3 while mapping rows
                self._update_busy(
                    f"Preparing rows… {i + 1:,} / {total_rows:,}",
                    value=2,
                    maximum=4,
                )

        self._all_rows = records
        dedup_vals = [r.get(self._dedup_key, "") for r in records if r.get(self._dedup_key)]
        self._update_busy("Checking for duplicates…", value=3, maximum=4)
        asyncio.ensure_future(self._check_dupes(records, dedup_vals))

    async def _check_dupes(self, records: List[dict], keys: List[str]) -> None:
        try:
            existing: set = await self._exist_fn(keys)
        except Exception:
            existing = set()

        self._update_busy("Building preview…", value=4, maximum=4)
        self._new_rows = [r for r in records
                          if r.get(self._dedup_key) not in existing]
        dupe_count = len(records) - len(self._new_rows)

        self._fill_preview(self._new_rows[:10])
        _hide_import_upload_chrome(self._drop, self._browse_row)
        self._clear_busy(enable_import=bool(self._new_rows))
        self._stats_lbl.setText(
            f"New records: {len(self._new_rows):,}     "
            f"Duplicates (skipped): {dupe_count:,}"
        )
        self._import_btn.setText(f"Import {len(self._new_rows):,} Records")

    def _fill_preview(self, rows: List[dict]) -> None:
        t = self._preview_tbl
        t.setRowCount(0)
        keys = list(self._col_map.keys())
        for row in rows:
            r = t.rowCount()
            t.insertRow(r)
            for c, key in enumerate(keys):
                if c < t.columnCount():
                    t.setItem(r, c, _cell(row.get(key, "")))
            _finish_table_row(t, r)

    def _do_import(self) -> None:
        if self._busy or not self._new_rows:
            return
        self._import_btn.setEnabled(False)
        self._import_btn.setText("Importing…")
        self._set_busy("Checking trucks against fleet…", value=0, maximum=0)
        asyncio.ensure_future(self._async_import())

    async def _async_import(self) -> None:
        from tahmeed.ui.async_utils import pause_background_polls

        with pause_background_polls(self):
            try:
                from tahmeed.ui.accountant.import_truck_gate import run_import_truck_gate
                from tahmeed.services.import_truck_check import truck_field_for

                rows = list(self._new_rows)
                skipped = 0
                if truck_field_for(self._feed_type):
                    # Gate has its own progress dialog — hide our overlay while it runs
                    self._loading.hide_loading()
                    gate = await run_import_truck_gate(
                        self,
                        rows,
                        feed_key=self._feed_type,
                        upload_id=self._upload_id,
                        source_filename=self._source_filename,
                        can_add=True,
                    )
                    if gate.aborted:
                        self._clear_busy(enable_import=True)
                        self._import_btn.setText(f"Import {len(self._new_rows):,} Records")
                        return
                    rows = gate.rows
                    skipped = gate.skipped_count
                    if not rows and skipped:
                        self._clear_busy()
                        QMessageBox.information(
                            self,
                            "Import",
                            f"No rows imported. {skipped:,} parked in the Skipped tab "
                            "for follow-up.",
                        )
                        self.imported.emit(0)
                        self.accept()
                        return
                    if not rows:
                        self._clear_busy(enable_import=True)
                        self._import_btn.setText(f"Import {len(self._new_rows):,} Records")
                        return

                total = len(rows)
                self._set_busy(
                    f"Saving 0 of {total:,} records…",
                    value=0,
                    maximum=max(1, total),
                )

                async def _on_save_progress(done: int, tot: int) -> None:
                    self._update_busy(
                        f"Saving {done:,} of {tot:,} records…",
                        value=done,
                        maximum=max(1, tot),
                    )
                    await asyncio.sleep(0)

                saved = await self._save_fn(rows, progress=_on_save_progress)
                self._last_skipped = skipped
                self._clear_busy()
                self.imported.emit(saved)
                self.accept()
            except Exception as exc:
                self._clear_busy(enable_import=True)
                QMessageBox.critical(self, "Import Error", str(exc))
                self._import_btn.setText(f"Import {len(self._new_rows):,} Records")


# ═══════════════════════════════════════════════════════════════════════════════
#  1. TollPlazaWidget
# ═══════════════════════════════════════════════════════════════════════════════

def _write_xlsx_template(path: str, title: str, headers: List[str]) -> None:
    """Write an empty import template workbook with a title row and header row."""
    if not _HAS_OPENPYXL:
        raise RuntimeError("openpyxl is required to generate Excel templates.")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Import"
    if title:
        ws.append([title])
    ws.append(headers)
    wb.save(path)


_TOLL_COL_MAP = {
    "toll_date":    ["toll date", "date", "transaction date"],
    "toll_plaza":   ["toll plaza", "plaza", "station"],
    "client_name":  ["client name", "client", "account name"],
    "card_no":      ["card no", "card number", "card"],
    "vehicle_reg":  ["vehicle reg", "vehicle", "vehicle registration", "plate"],
    "vehicle_class":["vehicle class", "class"],
    "tender_amount":["tender", "tender (zmw)", "amount", "tender amount", "zmw"],
    "receipt_no":   ["receipt no", "receipt", "receipt number", "receipt no."],
    "device":       ["device code", "device", "device id"],
    "lane":         ["lane"],
    "cashier_name": ["cashier", "cashier name", "operator"],
}

# Column headers shown in the full per-record detail table
_TOLL_DETAIL_HEADERS = [
    "TOLL DATE", "TOLL PLAZA", "CLIENT NAME", "CARD NO", "VEHICLE REG",
    "CLASS", "TENDER (ZMW)", "RECEIPT NO", "DEVICE", "LANE", "CASHIER",
]

# Summary columns shown in the upload-list browse table
# (checkbox + ACTION added via upload_browse_headers)
_TOLL_BROWSE_HEADERS = upload_browse_headers([
    "UPLOAD DATE", "FILE NAME", "RECORDS", "TOTAL (ZMW)", "DATE RANGE",
])

_TOLL_TEMPLATE_TITLE = "Dot Com Zambia — Toll Plaza Export"

_TOLL_MONTHS: List[Tuple[str, int]] = [
    ("All Months", 0),
    ("January", 1), ("February", 2), ("March", 3), ("April", 4),
    ("May", 5), ("June", 6), ("July", 7), ("August", 8),
    ("September", 9), ("October", 10), ("November", 11), ("December", 12),
]

_TOLL_SCROLL_CHUNK = 50
_SCROLL_CHUNK = 50


def _feed_sort_reload(widget) -> Callable[[str, bool], None]:
    """Return a sort-changed callback that reloads the feed widget from skip 0."""

    def _on_sort(_field: str, _asc: bool) -> None:
        widget._reset_and_load()

    return _on_sort


def _clear_upload_detail_filters(widget) -> None:
    clear_upload_detail_filters(widget)


def _toll_fill_detail_row(t: QTableWidget, r: int, rec: dict) -> None:
    """Populate one Toll Plaza record row (shared by detail + all-entries views)."""
    t.setItem(r,  0, _cell(str(rec.get("toll_date",    "") or "")))
    t.setItem(r,  1, _cell(str(rec.get("toll_plaza",   "") or "")))
    t.setItem(r,  2, _cell(str(rec.get("client_name",  "") or "")))
    t.setItem(r,  3, _cell(str(rec.get("card_no",      "") or "")))
    t.setItem(r,  4, _cell(str(rec.get("vehicle_reg",  "") or "")))
    t.setItem(r,  5, _cell(str(rec.get("vehicle_class","") or "")))
    t.setItem(r,  6, _cell(
        _fmt_num(rec.get("tender_amount"), "", 0),
        align=Qt.AlignRight | Qt.AlignVCenter,
    ))
    t.setItem(r,  7, _cell(str(rec.get("receipt_no",   "") or "")))
    t.setItem(r,  8, _cell(str(rec.get("device",       "") or "")))
    t.setItem(r,  9, _cell(str(rec.get("lane",         "") or ""),
                           align=Qt.AlignCenter | Qt.AlignVCenter))
    t.setItem(r, 10, _cell(str(rec.get("cashier_name", "") or "")))
    _finish_table_row(t, r)


def _toll_export_row(rec: dict) -> list:
    return [
        rec.get("toll_date") or "",
        rec.get("toll_plaza") or "",
        rec.get("client_name") or "",
        rec.get("card_no") or "",
        rec.get("vehicle_reg") or "",
        rec.get("vehicle_class") or "",
        _export_num(rec.get("tender_amount")),
        rec.get("receipt_no") or "",
        rec.get("device") or "",
        rec.get("lane") or "",
        rec.get("cashier_name") or "",
    ]


def _pcongo_export_row(rec: dict) -> list:
    return [
        rec.get("sn") or "",
        rec.get("ledger_id") or "",
        rec.get("payment_date") or "",
        rec.get("transaction_type") or "",
        _export_num(rec.get("amount")),
        rec.get("running_bal") or "",
        rec.get("cashier") or "",
        rec.get("vehicle_no") or "",
        rec.get("direction") or "",
        rec.get("gate_in") or "",
        rec.get("transaction_details") or "",
    ]


def _pcongo_deposit_export_row(rec: dict) -> list:
    import_dt = rec.get("import_date")
    upload_str = (
        import_dt.strftime("%d %b %Y  %H:%M")
        if isinstance(import_dt, datetime)
        else (str(import_dt) if import_dt else "")
    )
    return [
        rec.get("payment_date") or "",
        rec.get("ledger_id") or "",
        _export_num(rec.get("amount")),
        rec.get("running_bal") or "",
        rec.get("cashier") or "",
        rec.get("transaction_details") or "",
        rec.get("source_filename") or "",
        upload_str,
    ]


def _congo_export_row(rec: dict) -> list:
    serial = rec.get("serial_no")
    return [
        "" if serial is None else str(serial),
        rec.get("date_str") or "",
        rec.get("lpo_no") or "",
        rec.get("truck_no") or "",
        rec.get("description") or "",
        _export_num(rec.get("amount_usd")),
    ]


def _kimvi_export_row(rec: dict) -> list:
    serial = rec.get("serial_no")
    return [
        "" if serial is None else str(serial),
        rec.get("date_str") or "",
        rec.get("truck_no") or "",
        rec.get("description") or "",
        _export_num(rec.get("amount_usd")),
    ]


def _zambia_export_row(rec: dict) -> list:
    return [
        rec.get("date") or "",
        rec.get("type") or "",
        rec.get("plate_num") or "",
        rec.get("ticket_no") or "",
        _export_num(rec.get("debit")),
        _export_num(rec.get("credit")),
        _export_num(rec.get("balance")),
        rec.get("heading_to") or "",
    ]


def _afritrack_export_row(rec: dict) -> list:
    return [
        rec.get("row_index") or "",
        rec.get("truck") or "",
        _export_num(rec.get("days")),
        _export_num(rec.get("non_trans_days")),
        _export_num(rec.get("trans_days")),
        _export_num(rec.get("rate_per_day")),
        _export_num(rec.get("total_tahmeed")),
        _export_num(rec.get("total_invoice")),
        _export_num(rec.get("variance")),
        rec.get("remarks") or "",
    ]


def _rahntech_export_row(rec: dict) -> list:
    return [
        rec.get("sn") or "",
        rec.get("sales_date") or "",
        rec.get("trip_number") or "",
        rec.get("device_number") or "",
        rec.get("truck_number") or "",
        rec.get("driver_name") or "",
        rec.get("do_number") or "",
    ]


def _comesa_export_row(rec: dict) -> list:
    return [
        rec.get("name") or "",
        rec.get("card_no") or "",
        rec.get("valid_from") or "",
        rec.get("valid_to") or "",
        rec.get("truck_reg") or "",
        _export_num(rec.get("premium")),
        rec.get("month") or "",
    ]


def _third_party_export_row(rec: dict) -> list:
    return [
        rec.get("name") or "",
        rec.get("reg_no") or "",
        _export_num(rec.get("premium")),
        _export_num(rec.get("vat")),
        _export_num(rec.get("total_premium")),
        rec.get("month") or "",
        rec.get("status") or "",
    ]


class _SegmentTabBar(QWidget):
    """Two-or-more-option segmented tab control."""

    tab_changed = Signal(int)

    def __init__(
        self,
        labels: List[str],
        parent: QWidget | None = None,
        *,
        stretch: bool = True,
    ) -> None:
        super().__init__(parent)
        self._index = 0
        self._labels: List[str] = list(labels)
        self._badges: List[int] = [0] * len(labels)
        self._buttons: List[QPushButton] = []
        self.setStyleSheet("background:transparent;")
        hl = QHBoxLayout(self)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(4)
        for i, label in enumerate(labels):
            btn = QPushButton(label)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFixedHeight(32)
            btn.clicked.connect(lambda checked=False, idx=i: self.set_index(idx))
            self._buttons.append(btn)
            hl.addWidget(btn)
        if stretch:
            hl.addStretch()
        self._apply_styles()

    def set_index(self, idx: int, emit: bool = True) -> None:
        if idx < 0 or idx >= len(self._buttons):
            return
        self._index = idx
        self._apply_styles()
        if emit:
            self.tab_changed.emit(idx)

    def current_index(self) -> int:
        return self._index

    def set_badge(self, idx: int, count: int) -> None:
        """Show a count on a segment (e.g. Skipped). Hidden when count is 0."""
        if idx < 0 or idx >= len(self._buttons):
            return
        n = max(0, int(count or 0))
        if self._badges[idx] == n:
            self._sync_button_text(idx)
            return
        self._badges[idx] = n
        self._sync_button_text(idx)

    def _sync_button_text(self, idx: int) -> None:
        label = self._labels[idx]
        n = self._badges[idx]
        if n > 0:
            text = f"{label} ({n:,})" if n < 1000 else f"{label} (999+)"
        else:
            text = label
        self._buttons[idx].setText(text)

    def _apply_styles(self) -> None:
        active = (
            f"QPushButton{{background:{_BLUE};color:#FFF;border:none;border-radius:5px;"
            f"font-size:12px;font-weight:600;font-family:'Segoe UI';padding:0 16px;}}"
            f"QPushButton:hover{{background:#005EA3;}}"
        )
        inactive = (
            f"QPushButton{{background:{_WHITE};color:{_T1};border:1px solid {_BORDER};"
            f"border-radius:5px;font-size:12px;font-family:'Segoe UI';padding:0 16px;}}"
            f"QPushButton:hover{{background:{_BG};}}"
        )
        for i, btn in enumerate(self._buttons):
            btn.setStyleSheet(active if i == self._index else inactive)
            self._sync_button_text(i)


def _bind_skipped_segment_badge(
    tabs: "_SegmentTabBar",
    skipped_index: int,
    skipped_tab: QWidget,
    *,
    feed_key: str = "",
) -> None:
    """Keep the Skipped segment count in sync; also fetch once for lazy hosts."""
    count_changed = getattr(skipped_tab, "count_changed", None)
    if count_changed is not None:
        count_changed.connect(
            lambda n, idx=skipped_index: tabs.set_badge(idx, n)
        )
    key = feed_key or str(getattr(skipped_tab, "_feed_key", "") or "")
    if key:
        _schedule_skipped_badge(tabs, skipped_index, key)


def _schedule_skipped_badge(
    tabs: "_SegmentTabBar",
    skipped_index: int,
    feed_key: str,
) -> None:
    """Fetch live skipped count for a feed and paint the segment badge."""
    async def _run() -> None:
        from tahmeed.services import accountant_service as svc

        try:
            n = await svc.count_skipped_import_rows(feed_key)
        except Exception:
            return
        tabs.set_badge(skipped_index, n)

    try:
        asyncio.ensure_future(_run())
    except Exception:
        pass


def _populate_year_combo(cb: QComboBox, years: List[int], selected_year: int) -> int:
    """Rebuild a year filter combo from uploaded data; return the active year."""
    cb.blockSignals(True)
    cb.clear()
    cb.addItem("All Years", 0)
    for year in years:
        cb.addItem(str(year), year)
    active = selected_year
    if selected_year > 0:
        idx = cb.findData(selected_year)
        if idx >= 0:
            cb.setCurrentIndex(idx)
        else:
            active = 0
            cb.setCurrentIndex(0)
    cb.blockSignals(False)
    return active


def _make_feed_chrome_bar(tabs: _SegmentTabBar) -> Tuple[QFrame, QHBoxLayout]:
    """Single compact row: filters (left) · stretch · tabs (right). Height 44px."""
    chrome = QFrame()
    chrome.setObjectName("feedChromeBar")
    chrome.setStyleSheet(
        f"QFrame#feedChromeBar{{background:{_HDR_BG};border:1px solid {_BORDER};"
        f"border-radius:6px;}}"
    )
    chrome.setFixedHeight(44)
    hl = QHBoxLayout(chrome)
    hl.setContentsMargins(8, 4, 8, 4)
    hl.setSpacing(8)

    filter_host = QWidget()
    filter_host.setStyleSheet("background:transparent;")
    filter_host.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
    filter_hl = QHBoxLayout(filter_host)
    filter_hl.setContentsMargins(0, 0, 0, 0)
    filter_hl.setSpacing(8)
    hl.addWidget(filter_host, 0, Qt.AlignVCenter)

    hl.addStretch(1)

    tabs.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
    hl.addWidget(tabs, 0, Qt.AlignRight | Qt.AlignVCenter)
    return chrome, filter_hl


def _chrome_clear_host(host_hl: QHBoxLayout) -> None:
    """Remove widgets from a chrome host layout without promoting Windows HWNDs.

    ``setParent(None)`` turns a visible QWidget into a top-level window on
    Windows (taskbar previews for Search / All Years / Money In·Out·Bal, etc.).
    Hide and leave the parent alone — ``addWidget`` reparents when parked again.
    """
    while host_hl.count():
        item = host_hl.takeAt(0)
        w = item.widget()
        if w is not None:
            w.hide()


def _chrome_set_filters(filter_hl: QHBoxLayout, widgets: List[QWidget]) -> None:
    """Replace chrome filter host contents (widgets are reparented, not deleted)."""
    _chrome_clear_host(filter_hl)
    for w in widgets:
        filter_hl.addWidget(w, 0, Qt.AlignVCenter)
        w.show()


class _FeedRibbonPageMixin:
    """Shared ribbon + chrome wiring for Separate Expenses feed shells.

    Expects subclasses to set before calling ``_wire_feed_ribbon``:
      ``_ribbon``, ``_tabs``, ``_chrome_filters``, ``_main_stack``,
      and usually ``_all_entries`` / ``_upload_stack`` / ``_browse`` /
      ``_detail`` / ``_skipped``.
    Optional: ``_ribbon_filter_tab_indexes`` (default ``{0}``).
    """

    _ribbon_filter_tab_indexes: set = {0}

    def _wire_feed_ribbon(self) -> None:
        r = self._ribbon
        r.find_clicked.connect(self._on_ribbon_find)
        r.export_clicked.connect(self._on_ribbon_export)
        r.print_clicked.connect(self._on_ribbon_print)
        r.clear_filters_clicked.connect(self._on_ribbon_clear_filters)
        r.recalculate_clicked.connect(self._on_ribbon_recalculate)
        r.columns_clicked.connect(self._on_ribbon_columns)
        r.delete_clicked.connect(self._on_ribbon_delete)
        if hasattr(self, "_open_import"):
            r.import_clicked.connect(self._open_import)
        elif hasattr(self, "_do_import"):
            r.import_clicked.connect(self._do_import)
        if hasattr(self, "_download_template"):
            r.download_template_clicked.connect(self._download_template)
        if hasattr(self, "_open_bulk_import"):
            r.bulk_import_clicked.connect(self._open_bulk_import)

    def _ribbon_page(self, idx: int):
        """Widget for tab ``idx`` (override when the list page is the shell itself)."""
        return self._main_stack.widget(idx)

    def _uploads_browse_active(self) -> bool:
        """True when the Uploads tab is showing the browse list (not detail)."""
        uploads_tab = getattr(self, "_ribbon_uploads_tab", 1)
        if self._tabs.current_index() != uploads_tab:
            return False
        browse = getattr(self, "_browse", None)
        if browse is None:
            return False
        stack = getattr(self, "_upload_stack", None)
        return stack is None or stack.currentIndex() == 0

    def _uploads_detail_active(self) -> bool:
        """True when the Uploads tab is showing a single-upload detail page."""
        uploads_tab = getattr(self, "_ribbon_uploads_tab", 1)
        if self._tabs.current_index() != uploads_tab:
            return False
        stack = getattr(self, "_upload_stack", None)
        return stack is not None and stack.currentIndex() == 1

    def _sync_ribbon_upload_delete(self) -> None:
        """Enable ENTRY → Delete only when Uploads browse has checked rows."""
        if not hasattr(self, "_ribbon"):
            return
        n = 0
        if self._uploads_browse_active():
            browse = getattr(self, "_browse", None)
            if browse is not None and hasattr(browse, "_selected_uploads"):
                n = len(browse._selected_uploads())
        self._ribbon.set_entry_actions_enabled(delete=n > 0)
        tip = (
            "Delete selected uploads"
            if self._uploads_browse_active()
            else "Delete selected entry (coming later)"
        )
        self._ribbon.set_delete_tooltip(tip)

    def _on_ribbon_delete(self) -> None:
        if self._uploads_detail_active():
            detail = getattr(self, "_detail", None)
            if detail is not None and hasattr(detail, "_request_delete"):
                detail._request_delete()
            return
        if not self._uploads_browse_active():
            return
        browse = getattr(self, "_browse", None)
        if browse is not None and hasattr(browse, "_emit_bulk_delete"):
            browse._emit_bulk_delete()

    def _sync_upload_chrome(self) -> None:
        """Re-park browse/detail totals / Delete after browse ↔ detail switches."""
        if hasattr(self, "_tabs"):
            self._sync_chrome_for_tab(self._tabs.current_index())

    def _sync_chrome_for_tab(self, idx: int) -> None:
        page = self._ribbon_page(idx)
        widgets: List[QWidget] = []
        summary = None
        on_uploads_browse = False
        on_uploads_detail = False
        uploads_tab = getattr(self, "_ribbon_uploads_tab", 1)
        if idx in getattr(self, "_ribbon_filter_tab_indexes", {0}):
            if hasattr(page, "filter_widgets"):
                widgets = list(page.filter_widgets())
            elif page is getattr(self, "_all_entries", None) and hasattr(
                self._all_entries, "filter_widgets"
            ):
                widgets = list(self._all_entries.filter_widgets())
            if hasattr(page, "summary_widget"):
                summary = page.summary_widget()
        elif idx == uploads_tab:
            browse = getattr(self, "_browse", None)
            detail = getattr(self, "_detail", None)
            stack = getattr(self, "_upload_stack", None)
            if stack is not None and stack.currentIndex() == 1 and detail is not None:
                on_uploads_detail = True
                if hasattr(detail, "summary_widget"):
                    summary = detail.summary_widget()
            elif browse is not None and (stack is None or stack.currentIndex() == 0):
                on_uploads_browse = True
                if hasattr(browse, "summary_widget"):
                    summary = browse.summary_widget()
        _chrome_set_filters(self._chrome_filters, widgets)
        # Totals live on the ribbon far-right (not the chrome filter bar).
        if hasattr(self, "_ribbon") and hasattr(self._ribbon, "set_summary_widget"):
            self._ribbon.set_summary_widget(summary)
        # Detail keeps Find/Clear useful even though filters are not in chrome.
        self._ribbon.set_filter_actions_enabled(bool(widgets) or on_uploads_detail)
        if on_uploads_browse:
            self._sync_ribbon_upload_delete()
        elif on_uploads_detail:
            self._ribbon.set_entry_actions_enabled(delete=True)
            self._ribbon.set_delete_tooltip("Delete this upload")
        else:
            self._ribbon.set_entry_actions_enabled(delete=False)
            self._ribbon.set_delete_tooltip("Delete selected entry (coming later)")

    def _ribbon_active_list_page(self):
        """Page that owns list filters / export (All Entries or similar)."""
        idx = self._tabs.current_index()
        if idx in getattr(self, "_ribbon_filter_tab_indexes", {0}):
            return self._ribbon_page(idx)
        return getattr(self, "_all_entries", None)

    def _on_ribbon_find(self) -> None:
        if self._uploads_detail_active():
            detail = getattr(self, "_detail", None)
            if detail is not None and hasattr(detail, "focus_search"):
                detail.focus_search()
            return
        indexes = getattr(self, "_ribbon_filter_tab_indexes", {0})
        if self._tabs.current_index() not in indexes:
            self._tabs.set_index(min(indexes))
        page = self._ribbon_active_list_page()
        if page is not None and hasattr(page, "focus_search"):
            page.focus_search()

    def _on_ribbon_export(self, scope: str) -> None:
        idx = self._tabs.current_index()
        target = None
        if idx in getattr(self, "_ribbon_filter_tab_indexes", {0}):
            target = self._ribbon_page(idx)
        elif (
            hasattr(self, "_upload_stack")
            and self._tabs.current_index() == getattr(self, "_ribbon_uploads_tab", 1)
            and self._upload_stack.currentIndex() == 1
            and hasattr(self, "_detail")
        ):
            target = self._detail
        if target is None or not hasattr(target, "_on_export_filtered"):
            QMessageBox.information(
                self, "Export",
                "Open a list tab (or an upload detail) to export records.",
            )
            return
        if scope == "all":
            target._on_export_all()
        else:
            target._on_export_filtered()

    @staticmethod
    def _ribbon_table_of(page) -> QWidget | None:
        """Prefer ``_tbl`` (SM Burhani) then a real ``_table`` widget."""
        if page is None:
            return None
        for name in ("_tbl", "_table"):
            t = getattr(page, name, None)
            if t is not None and hasattr(t, "render") and hasattr(t, "resizeColumnsToContents"):
                return t
        return None

    def _on_ribbon_print(self) -> None:
        try:
            from PySide6.QtPrintSupport import QPrintDialog, QPrinter
        except ImportError:
            QMessageBox.information(
                self, "Print",
                "Print support is not available in this build.\nUse Export instead.",
            )
            return
        idx = self._tabs.current_index()
        page = self._ribbon_page(idx)
        table = self._ribbon_table_of(page)
        if (
            table is None
            and hasattr(self, "_upload_stack")
            and idx == getattr(self, "_ribbon_uploads_tab", 1)
        ):
            if self._upload_stack.currentIndex() == 1 and hasattr(self, "_detail"):
                table = self._ribbon_table_of(self._detail)
            elif hasattr(self, "_browse"):
                table = self._ribbon_table_of(self._browse)
        if table is None:
            QMessageBox.information(self, "Print", "Nothing to print on this tab.")
            return
        printer = QPrinter(QPrinter.HighResolution)
        dlg = QPrintDialog(printer, self)
        if dlg.exec() != QDialog.Accepted:
            return
        table.render(printer)

    def _on_ribbon_clear_filters(self) -> None:
        if self._uploads_detail_active():
            detail = getattr(self, "_detail", None)
            if detail is not None:
                _clear_upload_detail_filters(detail)
            return
        indexes = getattr(self, "_ribbon_filter_tab_indexes", {0})
        if self._tabs.current_index() not in indexes:
            self._tabs.set_index(min(indexes))
        page = self._ribbon_active_list_page()
        if page is not None and hasattr(page, "_clear_filters"):
            page._clear_filters()

    def _on_ribbon_recalculate(self) -> None:
        idx = self._tabs.current_index()
        page = self._ribbon_page(idx)
        if (
            hasattr(self, "_upload_stack")
            and idx == getattr(self, "_ribbon_uploads_tab", 1)
            and self._upload_stack.currentIndex() == 1
        ):
            doc = getattr(getattr(self, "_detail", None), "_upload_doc", None)
            if doc and hasattr(self._detail, "load_upload"):
                self._detail.load_upload(doc)
                return
        if hasattr(page, "refresh"):
            page.refresh()
        elif hasattr(self, "_skipped") and page is self._skipped:
            self._skipped.refresh()

    def _on_ribbon_columns(self) -> None:
        idx = self._tabs.current_index()
        page = self._ribbon_page(idx)
        if hasattr(page, "autofit_columns"):
            page.autofit_columns()
            return
        table = self._ribbon_table_of(page)
        if (
            table is None
            and hasattr(self, "_upload_stack")
            and idx == getattr(self, "_ribbon_uploads_tab", 1)
        ):
            if self._upload_stack.currentIndex() == 1:
                table = self._ribbon_table_of(getattr(self, "_detail", None))
            else:
                table = self._ribbon_table_of(getattr(self, "_browse", None))
        if table is not None:
            table.resizeColumnsToContents()


class _LiftedFiltersMixin:
    """Shared helpers for list pages whose filters live in the feed chrome bar."""

    def filter_widgets(self) -> List[QWidget]:
        return list(getattr(self, "_chrome_filter_widgets", []))

    def summary_widget(self) -> QWidget | None:
        """Optional Money In/Out/Balance stack for the chrome far-right slot."""
        return getattr(self, "_chrome_summary_widget", None)

    def focus_search(self) -> None:
        edit = getattr(self, "_search_edit", None)
        if edit is not None:
            edit.setFocus(Qt.ShortcutFocusReason)
            edit.selectAll()

    def autofit_columns(self) -> None:
        table = getattr(self, "_table", None)
        if table is not None:
            table.resizeColumnsToContents()

    def _chrome_stash(self) -> QWidget:
        """Hidden child that owns lifted chrome widgets when they are not parked."""
        stash = getattr(self, "_chrome_stash_host", None)
        if stash is None:
            stash = QWidget(self)
            stash.hide()
            stash.setAttribute(Qt.WA_NativeWindow, False)
            self._chrome_stash_host = stash
        return stash

    def _park_on_stash(self, widget: QWidget) -> None:
        """Keep ``widget`` as a non-window child until the chrome bar claims it."""
        widget.setAttribute(Qt.WA_NativeWindow, False)
        widget.setParent(self._chrome_stash())
        widget.hide()

    def _register_chrome_filters(self, *widgets: QWidget) -> None:
        kept: List[QWidget] = []
        for w in widgets:
            if w is None:
                continue
            self._park_on_stash(w)
            kept.append(w)
        self._chrome_filter_widgets = kept

    def _register_chrome_summary(self, widget: QWidget | None) -> None:
        if widget is not None:
            self._park_on_stash(widget)
        self._chrome_summary_widget = widget


class _UploadDetailChromeMixin:
    """Compact upload-detail chrome shared by all Separate Expenses feeds.

    Ribbon owns Delete / Export / Money KPI. Page keeps ← All Uploads + crumb,
    then one row: Search + Clear (left) · sheet meta (right).
    """

    def summary_widget(self) -> QWidget | None:
        return getattr(self, "_chrome_summary_widget", None)

    def focus_search(self) -> None:
        edit = getattr(self, "_search_edit", None)
        if edit is not None:
            edit.setFocus(Qt.ShortcutFocusReason)
            edit.selectAll()

    def _chrome_stash(self) -> QWidget:
        stash = getattr(self, "_chrome_stash_host", None)
        if stash is None:
            stash = QWidget(self)
            stash.hide()
            stash.setAttribute(Qt.WA_NativeWindow, False)
            self._chrome_stash_host = stash
        return stash

    def _park_on_stash(self, widget: QWidget) -> None:
        widget.setAttribute(Qt.WA_NativeWindow, False)
        widget.setParent(self._chrome_stash())
        widget.hide()

    def _register_chrome_summary(self, widget: QWidget | None) -> None:
        if widget is not None:
            self._park_on_stash(widget)
        self._chrome_summary_widget = widget

    def _add_upload_detail_nav(self, layout: QVBoxLayout) -> None:
        """Back + breadcrumb only — Delete/Export live on the ribbon."""
        nav = QWidget()
        nav.setStyleSheet("background:transparent;")
        navl = QHBoxLayout(nav)
        navl.setContentsMargins(0, 0, 0, 0)
        navl.setSpacing(8)
        back_btn = _btn("← All Uploads", primary=False, height=30)
        back_btn.clicked.connect(self.back_requested)
        navl.addWidget(back_btn)
        self._crumb_lbl = _lbl("", size=12, color=_T2)
        navl.addWidget(self._crumb_lbl)
        navl.addStretch()
        layout.addWidget(nav)

    def _add_upload_detail_filter_row(
        self,
        layout: QVBoxLayout,
        *,
        placeholder: str,
        on_search,
        search_width: int = 300,
    ) -> None:
        """Search + Clear on the left; sheet meta label on the right."""
        tb = QWidget()
        tb.setStyleSheet("background:transparent;")
        tbl = QHBoxLayout(tb)
        tbl.setContentsMargins(0, 0, 0, 0)
        tbl.setSpacing(8)

        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText(placeholder)
        self._search_edit.setFixedWidth(search_width)
        self._search_edit.setStyleSheet(_input_ss())
        self._search_edit.textChanged.connect(on_search)
        tbl.addWidget(self._search_edit)

        clear_btn = _btn("Clear", "mdi.filter-remove-outline", primary=False)
        clear_btn.clicked.connect(lambda: _clear_upload_detail_filters(self))
        tbl.addWidget(clear_btn)
        tbl.addStretch(1)

        self._info_lbl = _lbl("", size=12, weight=600, color=_T1)
        self._info_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        tbl.addWidget(self._info_lbl, 0, Qt.AlignRight | Qt.AlignVCenter)
        layout.addWidget(tb)

    def _park_detail_money_kpi(
        self, currency: str = "USD",
    ) -> Tuple[QWidget, QLabel, QLabel, QLabel]:
        """Ribbon far-right In/Out/Bal stack (not laid out in the page body)."""
        frame, in_lbl, out_lbl, bal_lbl = _make_chrome_money_kpi(currency)
        self._register_chrome_summary(frame)
        return frame, in_lbl, out_lbl, bal_lbl

    def _request_delete(self) -> None:
        if getattr(self, "_upload_doc", None):
            self.delete_requested.emit(self._upload_doc)


class _TollAllEntries(_LiftedFiltersMixin, _FeedExportMixin, QWidget):
    """Flat, filterable list of every Toll Plaza record — infinite scroll.

    Filter controls live in the feed chrome bar; table only here (no totals).
    """

    _export_title = "Toll Plaza"
    _export_filename = "TollPlaza"
    _export_headers = _TOLL_DETAIL_HEADERS
    _export_row_fn = staticmethod(_toll_export_row)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._search  = ""
        self._year    = 0
        self._month   = 0
        self._loaded  = 0
        self._total   = 0
        self._loading = False
        self._build()

    def _build_filter_controls(self) -> None:
        """Create filter widgets for the parent chrome bar (not laid out here)."""
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Search vehicle, plaza, receipt, cashier…")
        self._search_edit.setMinimumWidth(220)
        self._search_edit.setMaximumWidth(320)
        self._search_edit.setStyleSheet(_input_ss())
        self._search_edit.textChanged.connect(self._on_search)

        self._year_cb = QComboBox()
        self._year_cb.addItem("All Years", 0)
        self._year_cb.setFixedWidth(110)
        self._year_cb.setStyleSheet(_input_ss())
        self._year_cb.currentIndexChanged.connect(self._on_year)

        self._month_cb = QComboBox()
        for label, val in _TOLL_MONTHS:
            self._month_cb.addItem(label, val)
        self._month_cb.setFixedWidth(130)
        self._month_cb.setStyleSheet(_input_ss())
        self._month_cb.setEnabled(False)
        self._month_cb.currentIndexChanged.connect(self._on_month)

        self._date_host = QWidget()
        self._date_host.setStyleSheet("background:transparent;")
        date_hl = QHBoxLayout(self._date_host)
        date_hl.setContentsMargins(0, 0, 0, 0)
        date_hl.setSpacing(8)
        self._from_date, self._to_date = add_from_to_editors(
            date_hl, self._reset_and_load, input_ss=_input_ss(), lbl_factory=_lbl,
            optional=True,
        )
        self._register_chrome_filters(
            self._search_edit, self._year_cb, self._month_cb, self._date_host,
        )

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        self._build_filter_controls()
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(6)

        self._table = _make_table(_TOLL_DETAIL_HEADERS)
        self._table.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self._sort_state = wire_feed_table_sort(
            self._table, TOLL_DETAIL_SORT,
            default_field="transaction_date", default_asc=False,
            on_sort_changed=_feed_sort_reload(self),
        )
        _bind_feed_columns(self._table, "toll_all")
        vl.addWidget(self._table, 1)

        self._status_lbl = _lbl("", size=11, color=_TM)
        self._status_lbl.setAlignment(Qt.AlignCenter)
        vl.addWidget(self._status_lbl)

    def refresh(self) -> None:
        asyncio.ensure_future(self._reload_years_and_data())

    async def _reload_years_and_data(self) -> None:
        from tahmeed.services import accountant_service as svc
        # Overlay before the years query so the tab never looks idle/blank.
        self._begin_feed_loading()
        try:
            years = await svc.get_toll_plaza_available_years()
        except Exception:
            years = []
        self._year = _populate_year_combo(self._year_cb, years, self._year)
        if self._year <= 0:
            self._month = 0
            self._month_cb.blockSignals(True)
            self._month_cb.setCurrentIndex(0)
            self._month_cb.setEnabled(False)
            self._month_cb.blockSignals(False)
        self._reset_and_load()

    def _effective_month(self) -> int:
        return self._month if self._year > 0 else 0

    def _reset_and_load(self) -> None:
        self._loaded = 0
        self._total = 0
        self._table.setRowCount(0)
        asyncio.ensure_future(self._load_initial())

    def _update_status(self) -> None:
        if self._loading:
            suffix = "  •  Loading…"
        elif self._loaded >= self._total:
            suffix = ""
        else:
            suffix = "  •  Scroll down for more"
        self._status_lbl.setText(
            f"Showing {self._loaded:,} of {self._total:,}{suffix}"
        )

    async def _load_initial(self) -> None:
        if self._loading:
            return
        self._loading = True
        self._begin_feed_loading()
        self._update_status()
        try:
            from tahmeed.services import accountant_service as svc
            month = self._effective_month()
            try:
                recs, total = await asyncio.gather(
                    svc.get_toll_plaza_all_records(
                        self._search, self._year, month,
                        limit=_TOLL_SCROLL_CHUNK, skip=0, **self._date_kw(), **sort_kw(self._sort_state),
                    ),
                    svc.count_toll_plaza_all_records(self._search, self._year, month, **self._date_kw()),
                )
            except Exception:
                self._status_lbl.setText("Failed to load records.")
                return

            self._total = total
            self._append_rows(recs)
            self._loaded = len(recs)
            self._update_status()

        finally:
            self._loading = False
            self._end_feed_loading()

    async def _load_more(self) -> None:
        if self._loading or self._loaded >= self._total:
            return
        self._loading = True
        self._update_status()
        from tahmeed.services import accountant_service as svc
        month = self._effective_month()
        try:
            recs = await svc.get_toll_plaza_all_records(
                self._search, self._year, month,
                limit=_TOLL_SCROLL_CHUNK, skip=self._loaded, **self._date_kw(), **sort_kw(self._sort_state),
            )
        except Exception:
            self._loading = False
            self._update_status()
            return

        if recs:
            self._append_rows(recs)
            self._loaded += len(recs)
        self._loading = False
        self._update_status()

    def _append_rows(self, recs: List[dict]) -> None:
        for rec in recs:
            r = self._table.rowCount()
            self._table.insertRow(r)
            _toll_fill_detail_row(self._table, r, rec)

    async def _fetch_export_records(self, *, all_records: bool) -> List[dict]:
        from tahmeed.services import accountant_service as svc
        month = self._effective_month()
        search = "" if all_records else self._search
        date_kw = {} if all_records else self._date_kw()

        async def fetch(*, limit, skip):
            return await svc.get_toll_plaza_all_records(
                search, self._year, month,
                limit=limit, skip=skip, **date_kw, **sort_kw(self._sort_state),
            )

        return await _fetch_export_pages(fetch)

    def _on_scroll(self, value: int) -> None:
        bar = self._table.verticalScrollBar()
        if bar.maximum() <= 0:
            return
        if value >= bar.maximum() - 24:
            asyncio.ensure_future(self._load_more())

    def _on_search(self, text: str) -> None:
        self._search = text
        self._reset_and_load()

    def _date_kw(self) -> dict:
        if not hasattr(self, "_from_date"):
            return {}
        df, dt = read_from_to(self._from_date, self._to_date, optional=True)
        return {"date_from": df, "date_to": dt}

    def _on_year(self, _idx: int) -> None:
        self._year = int(self._year_cb.currentData() or 0)
        has_year = self._year > 0
        self._month_cb.setEnabled(has_year)
        if not has_year:
            self._month_cb.blockSignals(True)
            self._month_cb.setCurrentIndex(0)
            self._month_cb.blockSignals(False)
            self._month = 0
        if hasattr(self, "_from_date"):
            sync_from_to(
                self._from_date, self._to_date, self._year, self._month, optional=True,
            )
        self._reset_and_load()

    def _on_month(self, _idx: int) -> None:
        self._month = int(self._month_cb.currentData() or 0)
        if hasattr(self, "_from_date"):
            sync_from_to(
                self._from_date, self._to_date, self._year, self._month, optional=True,
            )
        self._reset_and_load()

    def _clear_filters(self) -> None:
        self._year, self._month = clear_list_filters(
            search_edit=self._search_edit,
            year_cb=self._year_cb,
            month_cb=self._month_cb,
            from_edit=self._from_date,
            to_edit=self._to_date,
        )
        reset_feed_sort(self._sort_state)
        self._reset_and_load()


# ─────────────────────────────────────────────────────────────────────────────
#  Upload Browse sub-widget — one row per import batch
# ─────────────────────────────────────────────────────────────────────────────

class _TollUploadBrowse(_UploadBrowseChromeMixin, QWidget):
    """Table of every Toll Plaza import batch. Clicking a row drills into it."""

    upload_clicked = Signal(object)   # emits the upload summary dict
    delete_clicked = Signal(object)
    bulk_delete_clicked = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._uploads: List[dict] = []
        self._build()

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)

        self._park_browse_totals(_TotalsBar(
            [("zmw", "ZMW "), ("count", "Total records: ")], chrome=True,
        ))

        self._table = _make_table(_TOLL_BROWSE_HEADERS)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.setColumnWidth(1, 160)
        self._table.setColumnWidth(2, 240)
        self._table.setColumnWidth(3, 80)
        self._table.setColumnWidth(4, 120)
        self._table.setStyleSheet(_table_style())
        _bind_feed_columns(self._table, "toll_browse_act")
        self._finish_upload_browse_columns()
        self._table.setCursor(Qt.PointingHandCursor)
        self._table.cellClicked.connect(self._on_browse_cell_clicked)
        self._table.setContextMenuPolicy(Qt.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._on_menu)
        self._add_upload_browse_toolbar(vl)
        vl.addWidget(self._table, 1)

        hint = _lbl(
            "Click a row to open it · use Action or ribbon Delete to trash uploads.",
            size=11, color=_TM,
        )
        hint.setAlignment(Qt.AlignCenter)
        vl.addWidget(hint)

    def refresh(self) -> None:
        asyncio.ensure_future(self._load())

    async def _load(self) -> None:
        from tahmeed.services import accountant_service as svc
        _show_widget_loading(self, "Loading toll plaza uploads…")
        try:
            uploads = await svc.get_toll_plaza_uploads()
            self._uploads = uploads
            self._fill(uploads)

        finally:
            _hide_widget_loading(self)

    def _fill(self, uploads: List[dict]) -> None:
        t = self._table
        t.setRowCount(0)
        total_zmw = 0.0
        total_recs = 0
        for up in uploads:
            r = t.rowCount()
            t.insertRow(r)
            import_dt = up.get("import_date")
            date_str = (
                import_dt.strftime("%d %b %Y  %H:%M")
                if isinstance(import_dt, datetime)
                else (str(import_dt) if import_dt else "—")
            )
            count = int(up.get("record_count", 0))
            zmw   = float(up.get("total_zmw", 0))
            min_d = str(up.get("min_toll_date", "") or "").strip()
            max_d = str(up.get("max_toll_date", "") or "").strip()
            date_range = f"{min_d[:10]} — {max_d[:10]}" if min_d else "—"

            t.setItem(r, 1, _cell(date_str))
            t.setItem(r, 2, _cell(up.get("source_filename") or "Unknown"))
            t.setItem(r, 3, _cell(f"{count:,}", align=Qt.AlignCenter | Qt.AlignVCenter))
            t.setItem(r, 4, _cell(f"{zmw:,.0f}", align=Qt.AlignRight | Qt.AlignVCenter))
            t.setItem(r, 5, _cell(date_range))
            self._put_upload_row_chrome(r)
            _finish_table_row(t, r)
            total_zmw  += zmw
            total_recs += count

        self._totals.set_total("zmw",   total_zmw,  "ZMW ")
        self._totals.set_total("count", total_recs, "")
        self._sync_bulk_delete_btn()

    def _on_menu(self, pos) -> None:
        row = self._table.rowAt(pos.y())
        if not (0 <= row < len(self._uploads)):
            return
        menu = apply_light_menu(QMenu(self))
        act = menu.addAction("Delete this upload")
        if menu.exec(self._table.viewport().mapToGlobal(pos)) == act:
            self.delete_clicked.emit(self._uploads[row])


# ─────────────────────────────────────────────────────────────────────────────
#  Upload Detail sub-widget — all records for one import batch
# ─────────────────────────────────────────────────────────────────────────────

class _TollUploadDetail(_UploadDetailChromeMixin, _FeedExportMixin, QWidget):
    """Full record table for a single Toll Plaza upload batch."""

    _export_title = "Toll Plaza Upload"
    _export_filename = "TollPlaza_Upload"
    _export_headers = _TOLL_DETAIL_HEADERS
    _export_row_fn = staticmethod(_toll_export_row)
    _export_svc = "get_toll_plaza_upload_records"
    _export_kind = "upload"

    back_requested = Signal()
    delete_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._upload_id = ""
        self._upload_doc: dict = {}
        self._search    = ""
        self._loaded    = 0
        self._total     = 0
        self._loading   = False
        self._build()

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)

        self._add_upload_detail_nav(vl)
        self._add_upload_detail_filter_row(
            vl,
            placeholder="Search vehicle, plaza, receipt, cashier…",
            on_search=self._on_search,
        )

        # ── Full record table ─────────────────────────────────────────────
        self._table = _make_table(_TOLL_DETAIL_HEADERS)
        self._table.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self._sort_state = wire_feed_table_sort(
            self._table, TOLL_DETAIL_SORT,
            default_field="transaction_date", default_asc=False,
            on_sort_changed=_feed_sort_reload(self),
        )
        _bind_feed_columns(self._table, "toll_detail")
        vl.addWidget(self._table, 1)

        self._totals = _TotalsBar([("zmw", "ZMW "), ("count", "Records: ")])
        vl.addWidget(self._totals)

        self._status_lbl = _lbl("", size=11, color=_TM)
        self._status_lbl.setAlignment(Qt.AlignCenter)
        vl.addWidget(self._status_lbl)

    def load_upload(self, upload_doc: dict) -> None:
        self._upload_doc = upload_doc
        self._upload_id = str(upload_doc.get("_id") or "")
        filename   = upload_doc.get("source_filename") or "Unknown file"
        count      = int(upload_doc.get("record_count", 0))
        zmw        = float(upload_doc.get("total_zmw", 0))
        import_dt  = upload_doc.get("import_date")
        date_str   = (
            import_dt.strftime("%d %b %Y")
            if isinstance(import_dt, datetime) else ""
        )
        self._crumb_lbl.setText(f"Uploads  ›  {filename}")
        self._info_lbl.setText(
            f"{filename}   •   {count:,} records   •   ZMW {zmw:,.0f}   •   {date_str}"
        )
        self._totals.set_total("zmw",   zmw,   "ZMW ")
        self._totals.set_total("count", count, "")

        # Reset search + pagination for this upload
        self._search = ""
        self._search_edit.blockSignals(True)
        self._search_edit.setText("")
        self._search_edit.blockSignals(False)
        self._reset_and_load()

    def _reset_and_load(self) -> None:
        self._loaded = 0
        self._total = 0
        self._table.setRowCount(0)
        asyncio.ensure_future(self._load_initial())

    def _update_status(self) -> None:
        if self._loading:
            suffix = "  •  Loading…"
        elif self._loaded >= self._total:
            suffix = ""
        else:
            suffix = "  •  Scroll down for more"
        self._status_lbl.setText(
            f"Showing {self._loaded:,} of {self._total:,}{suffix}"
        )

    async def _load_initial(self) -> None:
        from tahmeed.services import accountant_service as svc
        if not self._upload_id or self._loading:
            return
        self._loading = True
        self._begin_feed_loading()
        self._update_status()
        try:
            try:
                recs, total = await asyncio.gather(
                    svc.get_toll_plaza_upload_records(
                        self._upload_id, self._search, _SCROLL_CHUNK, 0,
                        **sort_kw(self._sort_state),
                    ),
                    svc.count_toll_plaza_upload_records(self._upload_id, self._search),
                )
            except Exception:
                self._status_lbl.setText("Failed to load records.")
                return
            self._total = total
            self._append_rows(recs)
            self._loaded = len(recs)
            self._totals.set_total("count", total, "")
            self._update_status()

        finally:
            self._loading = False
            self._end_feed_loading()

    async def _load_more(self) -> None:
        from tahmeed.services import accountant_service as svc
        if not self._upload_id or self._loading or self._loaded >= self._total:
            return
        self._loading = True
        self._update_status()
        try:
            recs = await svc.get_toll_plaza_upload_records(
                self._upload_id, self._search, _SCROLL_CHUNK, self._loaded,
                **sort_kw(self._sort_state),
            )
        except Exception:
            self._loading = False
            self._update_status()
            return
        if recs:
            self._append_rows(recs)
            self._loaded += len(recs)
        self._loading = False
        self._update_status()

    def _append_rows(self, recs: List[dict]) -> None:
        for rec in recs:
            r = self._table.rowCount()
            self._table.insertRow(r)
            _toll_fill_detail_row(self._table, r, rec)

    def _on_scroll(self, value: int) -> None:
        bar = self._table.verticalScrollBar()
        if bar.maximum() <= 0:
            return
        if value >= bar.maximum() - 24:
            asyncio.ensure_future(self._load_more())

    def _on_search(self, text: str) -> None:
        self._search = text
        self._reset_and_load()


# ─────────────────────────────────────────────────────────────────────────────
#  1. TollPlazaWidget — master/detail shell
# ─────────────────────────────────────────────────────────────────────────────

class TollPlazaWidget(_FeedRibbonPageMixin, QWidget):
    """
    Toll Plaza main page.

    All Entries tab: every record across uploads with month/year filters and
    infinite scroll.  Uploads tab: batch browse list; clicking a row drills
    into the per-record detail view for that upload.

    Chrome: title + QB-style ribbon + filters left / tabs right (no totals).
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # Dashboard shows this shell first, then schedule_call(refresh) so the
        # tab switch is instant — do not load data inside __init__.
        self._build()

    def _build(self) -> None:
        from tahmeed.ui.widgets.feed_ribbon_toolbar import FeedRibbonToolbar

        # Canvas watermark comes from CircuitGeometryPage wrap at dashboard mount.
        self.setStyleSheet(f"background:{_BG};")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(16, 12, 16, 12)
        vl.setSpacing(8)

        vl.addWidget(_PageHeader("Toll Plaza", "mdi.boom-gate"))

        self._ribbon = FeedRibbonToolbar(
            import_label="Import from\nDot Com Zambia",
            import_tip="Import Dot Com Zambia spreadsheet",
        )
        self._wire_feed_ribbon()
        vl.addWidget(self._ribbon)

        self._tabs = _SegmentTabBar(
            ["All Entries", "Uploads", "Skipped"], stretch=False,
        )
        chrome, self._chrome_filters = _make_feed_chrome_bar(self._tabs)
        vl.addWidget(chrome)

        self._main_stack = QStackedWidget()
        self._main_stack.setStyleSheet("background:transparent;")

        # Eager: default All Entries only. Uploads / Skipped build on first visit.
        self._all_entries = _TollAllEntries()
        self._main_stack.addWidget(self._all_entries)

        self._upload_host = QWidget()
        self._upload_host.setStyleSheet("background:transparent;")
        self._upload_host_vl = QVBoxLayout(self._upload_host)
        self._upload_host_vl.setContentsMargins(0, 0, 0, 0)
        self._upload_host_vl.setSpacing(0)
        self._upload_stack: QStackedWidget | None = None
        self._browse = None
        self._detail = None
        self._main_stack.addWidget(self._upload_host)

        self._skipped_host = QWidget()
        self._skipped_host.setStyleSheet("background:transparent;")
        self._skipped_host_vl = QVBoxLayout(self._skipped_host)
        self._skipped_host_vl.setContentsMargins(0, 0, 0, 0)
        self._skipped = None
        self._main_stack.addWidget(self._skipped_host)

        self._tabs.tab_changed.connect(self._on_main_tab)
        vl.addWidget(self._main_stack, 1)
        self._sync_chrome_for_tab(0)
        _schedule_skipped_badge(self._tabs, 2, "toll_plaza")

    def _ensure_uploads(self) -> None:
        if self._browse is not None:
            return
        self._upload_stack = QStackedWidget()
        self._upload_stack.setStyleSheet("background:transparent;")
        self._browse = _TollUploadBrowse()
        self._browse.upload_clicked.connect(self._show_detail)
        self._browse.delete_clicked.connect(self._on_delete_upload)
        self._browse.bulk_delete_clicked.connect(self._on_bulk_delete_uploads)
        self._upload_stack.addWidget(self._browse)
        self._detail = _TollUploadDetail()
        self._detail.back_requested.connect(self._show_browse)
        self._detail.delete_requested.connect(self._on_delete_upload)
        self._upload_stack.addWidget(self._detail)
        self._upload_host_vl.addWidget(self._upload_stack, 1)

    def _ensure_skipped(self) -> None:
        if self._skipped is not None:
            return
        from tahmeed.ui.accountant.skipped_trucks_tab import SkippedTrucksTab
        self._skipped = SkippedTrucksTab("toll_plaza")
        _bind_skipped_segment_badge(self._tabs, 2, self._skipped, feed_key="toll_plaza")
        self._skipped_host_vl.addWidget(self._skipped, 1)

    def _on_main_tab(self, idx: int) -> None:
        if idx == 1:
            self._ensure_uploads()
        elif idx == 2:
            self._ensure_skipped()
        self._main_stack.setCurrentIndex(idx)
        self._sync_chrome_for_tab(idx)
        if idx == 1:
            self._show_browse()
        elif idx == 2 and self._skipped is not None:
            self._skipped.refresh()

    def refresh(self) -> None:
        # Only the visible default pane — other tabs load on first visit.
        self._all_entries.refresh()

    def _show_browse(self) -> None:
        self._ensure_uploads()
        assert self._upload_stack is not None and self._browse is not None
        self._upload_stack.setCurrentIndex(0)
        self._browse.refresh()
        self._sync_upload_chrome()

    def _show_detail(self, upload_doc: dict) -> None:
        self._ensure_uploads()
        assert self._upload_stack is not None and self._detail is not None
        self._tabs.set_index(1, emit=False)
        self._main_stack.setCurrentIndex(1)
        self._upload_stack.setCurrentIndex(1)
        self._detail.load_upload(upload_doc)
        self._sync_upload_chrome()

    def _download_template(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Import Template",
            "Toll_Plaza_Import_Template.xlsx",
            "Excel Files (*.xlsx)",
        )
        if not path:
            return
        try:
            _write_xlsx_template(path, _TOLL_TEMPLATE_TITLE, _TOLL_DETAIL_HEADERS)
            QMessageBox.information(
                self, "Template Saved",
                f"Empty template saved to:\n{path}\n\n"
                "Fill in your data using the column headers shown, then import the file.",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Template Error", str(exc))

    def _open_import(self) -> None:
        from tahmeed.services import accountant_service as svc
        dlg = ImportDialog(
            feed_type="toll_plaza",
            dedup_key="receipt_no",
            preview_headers=_TOLL_DETAIL_HEADERS,
            col_map=_TOLL_COL_MAP,
            save_fn=svc.save_imported_feed,
            exist_fn=lambda keys: svc.get_existing_feed_keys(keys, "toll_plaza"),
            auto_header_row=True,
            template_title=_TOLL_TEMPLATE_TITLE,
            template_headers=_TOLL_DETAIL_HEADERS,
            template_filename="Toll_Plaza_Import_Template.xlsx",
            parent=self,
        )
        dlg.imported.connect(self._on_imported)
        dlg.exec()

    def _on_imported(self, n: int) -> None:
        skipped = int(getattr(self.sender(), "_last_skipped", 0) or 0)
        msg = f"Imported {n:,} new records."
        if skipped:
            msg += f"\n{skipped:,} parked in Skipped for follow-up."
        QMessageBox.information(self, "Import Complete", msg)
        self._all_entries.refresh()
        self._show_browse()
        if skipped:
            self._ensure_skipped()
            self._tabs.set_index(2)
            if self._skipped is not None:
                self._skipped.refresh()
        else:
            self._tabs.set_index(1)

    def _on_delete_upload(self, upload_doc: dict) -> None:
        from tahmeed.ui.accountant.feed_upload_actions import confirm_move_upload_to_trash
        upload_id = str(upload_doc.get("_id") or "")
        if not upload_id:
            return
        filename = str(upload_doc.get("source_filename") or "Unknown file")
        count = int(upload_doc.get("record_count", 0))
        if not confirm_move_upload_to_trash(self, filename=filename, count=count):
            return
        from tahmeed.ui.async_utils import schedule_coro
        schedule_coro(self._delete_upload(upload_id, filename))

    async def _delete_upload(self, upload_id: str, filename: str = "") -> None:
        from tahmeed.ui.accountant.feed_upload_actions import soft_delete_upload_with_undo
        await soft_delete_upload_with_undo(
            self,
            feed_slug="toll-plaza",
            upload_id=upload_id,
            filename=filename,
            on_done=lambda: (self._all_entries.refresh(), self._show_browse()),
        )

    def _on_bulk_delete_uploads(self, docs: list) -> None:
        _start_bulk_upload_delete(
            self,
            docs,
            feed_slug="toll-plaza",
            on_done=lambda: (self._all_entries.refresh(), self._show_browse()),
        )


# ═══════════════════════════════════════════════════════════════════════════════
#  2. ParkingCongoWidget
# ═══════════════════════════════════════════════════════════════════════════════

_PCONGO_COL_MAP = {
    "sn":                  ["#", "sn", "s/n", "no"],
    "ledger_id":           ["ledger id", "ledger_id", "id"],
    "payment_date":        ["payment date", "date", "payment_date"],
    "transaction_type":    ["type", "transaction type", "trans type"],
    "amount":              ["amount", "amt"],
    "running_bal":         ["running bal", "running balance", "bal", "balance"],
    "cashier":             ["cashier"],
    "vehicle_no":          ["vehicle #", "vehicle no", "vehicle", "plate"],
    "direction":           ["direction", "dir"],
    "gate_in":             ["gate in", "in"],
    "transaction_details": ["transaction details", "details", "trans details", "ticket"],
}

_PCONGO_DETAIL_HEADERS = [
    "#", "LEDGER ID", "PAYMENT DATE", "TYPE", "AMOUNT", "RUNNING BAL",
    "CASHIER", "VEHICLE #", "DIRECTION", "GATE IN", "TRANSACTION DETAILS",
]

_PCONGO_TEMPLATE_HEADERS = [
    "#", "LEDGER ID", "PAYMENT DATE", "TYPE", "AMOUNT", "RUNNING BAL",
    "CASHIER", "VEHICLE #", "DIRECTION", "GATE IN", "TICKET",
]

_PCONGO_BROWSE_HEADERS = upload_browse_headers([
    "UPLOAD DATE", "FILE NAME", "RECORDS", "DATE RANGE",
])

_PCONGO_SCROLL_CHUNK = 50


def _pcongo_amount_color(amt_str: str) -> str:
    """Return green for credits (positive), red for debits (negative)."""
    try:
        return _GREEN if float(amt_str) > 0 else _RED
    except (ValueError, TypeError):
        return _T1


def _pcongo_is_deposit(rec: dict) -> bool:
    if rec.get("is_deposit"):
        return True
    return str(rec.get("transaction_type", "") or "").strip().lower() == "deposit"


def _pcongo_fill_detail_row(t: QTableWidget, r: int, rec: dict) -> None:
    """Populate one Parking Congo record row (shared by detail + all-entries views)."""
    amt_str = str(rec.get("amount", "") or "")
    is_deposit = _pcongo_is_deposit(rec)
    amt_color = _GREEN if is_deposit else _pcongo_amount_color(amt_str)
    try:
        amt_display = _fmt_num(float(amt_str), "", 2)
    except (ValueError, TypeError):
        amt_display = amt_str or "—"

    type_label = str(rec.get("transaction_type", "") or "")
    if is_deposit and type_label:
        type_label = type_label if type_label.upper() == "DEPOSIT" else "Deposit"

    t.setItem(r,  0, _cell(str(rec.get("sn", "") or "")))
    t.setItem(r,  1, _cell(str(rec.get("ledger_id", "") or "")))
    t.setItem(r,  2, _cell(str(rec.get("payment_date", "") or "")))
    t.setItem(r,  3, _cell(type_label, color=amt_color))
    t.setItem(r,  4, _cell(
        amt_display, align=Qt.AlignRight | Qt.AlignVCenter, color=amt_color,
    ))
    t.setItem(r,  5, _cell(
        str(rec.get("running_bal", "") or ""),
        align=Qt.AlignRight | Qt.AlignVCenter,
    ))
    t.setItem(r,  6, _cell(str(rec.get("cashier", "") or "")))
    vehicle = str(rec.get("vehicle_no", "") or "").strip()
    t.setItem(r,  7, _cell("—" if (is_deposit and not vehicle) else vehicle))
    t.setItem(r,  8, _cell(str(rec.get("direction", "") or "") or ("—" if is_deposit else "")))
    t.setItem(r,  9, _cell(str(rec.get("gate_in", "") or "") or ("—" if is_deposit else "")))
    t.setItem(r, 10, _cell(str(rec.get("transaction_details", "") or "")))
    _finish_table_row(t, r, bg=_GREEN_L if is_deposit else None)


class _ParkingCongoAllEntries(_LiftedFiltersMixin, _FeedExportMixin, QWidget):
    _export_title = "Parking Congo"
    _export_filename = "ParkingCongo"
    _export_headers = _PCONGO_DETAIL_HEADERS
    _export_row_fn = staticmethod(_pcongo_export_row)
    _export_svc = "get_parking_congo_all_records"

    """Flat, filterable list of every Parking Congo record — infinite scroll.

    Filter controls live in the feed chrome bar; table only here (no totals).
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._search  = ""
        self._year    = 0
        self._month   = 0
        self._loaded  = 0
        self._total   = 0
        self._loading = False
        self._build()

    def _build_filter_controls(self) -> None:
        """Create filter widgets for the parent chrome bar (not laid out here)."""
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Search vehicle, ledger ID, type, cashier…")
        self._search_edit.setMinimumWidth(220)
        self._search_edit.setMaximumWidth(320)
        self._search_edit.setStyleSheet(_input_ss())
        self._search_edit.textChanged.connect(self._on_search)

        self._year_cb = QComboBox()
        self._year_cb.addItem("All Years", 0)
        self._year_cb.setFixedWidth(110)
        self._year_cb.setStyleSheet(_input_ss())
        self._year_cb.currentIndexChanged.connect(self._on_year)

        self._month_cb = QComboBox()
        for label, val in _TOLL_MONTHS:
            self._month_cb.addItem(label, val)
        self._month_cb.setFixedWidth(130)
        self._month_cb.setStyleSheet(_input_ss())
        self._month_cb.setEnabled(False)
        self._month_cb.currentIndexChanged.connect(self._on_month)

        self._date_host = QWidget()
        self._date_host.setStyleSheet("background:transparent;")
        date_hl = QHBoxLayout(self._date_host)
        date_hl.setContentsMargins(0, 0, 0, 0)
        date_hl.setSpacing(8)
        self._from_date, self._to_date = add_from_to_editors(
            date_hl, self._reset_and_load, input_ss=_input_ss(), lbl_factory=_lbl,
            optional=True,
        )
        self._register_chrome_filters(
            self._search_edit, self._year_cb, self._month_cb, self._date_host,
        )

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        self._build_filter_controls()
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(6)

        self._table = _make_table(_PCONGO_DETAIL_HEADERS)
        self._table.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self._sort_state = wire_feed_table_sort(
            self._table, PARKING_CONGO_DETAIL_SORT,
            default_field="transaction_date", default_asc=False,
            on_sort_changed=_feed_sort_reload(self),
        )
        _bind_feed_columns(self._table, "pcongo")
        vl.addWidget(self._table, 1)

        self._status_lbl = _lbl("", size=11, color=_TM)
        self._status_lbl.setAlignment(Qt.AlignCenter)
        vl.addWidget(self._status_lbl)

    def refresh(self) -> None:
        asyncio.ensure_future(self._reload_years_and_data())

    async def _reload_years_and_data(self) -> None:
        from tahmeed.services import accountant_service as svc
        # Overlay before the years query so the tab never looks idle/blank.
        self._begin_feed_loading()
        try:
            years = await svc.get_parking_congo_available_years()
        except Exception:
            years = []
        self._year = _populate_year_combo(self._year_cb, years, self._year)
        if self._year <= 0:
            self._month = 0
            self._month_cb.blockSignals(True)
            self._month_cb.setCurrentIndex(0)
            self._month_cb.setEnabled(False)
            self._month_cb.blockSignals(False)
        self._reset_and_load()

    def _effective_month(self) -> int:
        return self._month if self._year > 0 else 0

    def _reset_and_load(self) -> None:
        self._loaded = 0
        self._total = 0
        self._table.setRowCount(0)
        asyncio.ensure_future(self._load_initial())

    def _update_status(self) -> None:
        if self._loading:
            suffix = "  •  Loading…"
        elif self._loaded >= self._total:
            suffix = ""
        else:
            suffix = "  •  Scroll down for more"
        self._status_lbl.setText(
            f"Showing {self._loaded:,} of {self._total:,}{suffix}"
        )

    async def _load_initial(self) -> None:
        if self._loading:
            return
        self._loading = True
        self._begin_feed_loading()
        self._update_status()
        try:
            from tahmeed.services import accountant_service as svc
            month = self._effective_month()
            try:
                recs, total = await asyncio.gather(
                    svc.get_parking_congo_all_records(
                        self._search, self._year, month,
                        limit=_PCONGO_SCROLL_CHUNK, skip=0, **self._date_kw(), **sort_kw(self._sort_state),
                    ),
                    svc.count_parking_congo_all_records(self._search, self._year, month, **self._date_kw()),
                )
            except Exception:
                self._status_lbl.setText("Failed to load records.")
                return

            self._total = total
            self._append_rows(recs)
            self._loaded = len(recs)
            self._update_status()

        finally:
            self._loading = False
            self._end_feed_loading()

    async def _load_more(self) -> None:
        if self._loading or self._loaded >= self._total:
            return
        self._loading = True
        self._update_status()
        from tahmeed.services import accountant_service as svc
        month = self._effective_month()
        try:
            recs = await svc.get_parking_congo_all_records(
                self._search, self._year, month,
                limit=_PCONGO_SCROLL_CHUNK, skip=self._loaded, **self._date_kw(), **sort_kw(self._sort_state),
            )
        except Exception:
            self._loading = False
            self._update_status()
            return

        if recs:
            self._append_rows(recs)
            self._loaded += len(recs)
        self._loading = False
        self._update_status()

    def _append_rows(self, recs: List[dict]) -> None:
        for rec in recs:
            r = self._table.rowCount()
            self._table.insertRow(r)
            _pcongo_fill_detail_row(self._table, r, rec)

    def _on_scroll(self, value: int) -> None:
        bar = self._table.verticalScrollBar()
        if bar.maximum() <= 0:
            return
        if value >= bar.maximum() - 24:
            asyncio.ensure_future(self._load_more())

    def _on_search(self, text: str) -> None:
        self._search = text
        self._reset_and_load()

    def _date_kw(self) -> dict:
        if not hasattr(self, "_from_date"):
            return {}
        df, dt = read_from_to(self._from_date, self._to_date, optional=True)
        return {"date_from": df, "date_to": dt}

    def _on_year(self, _idx: int) -> None:
        self._year = int(self._year_cb.currentData() or 0)
        has_year = self._year > 0
        self._month_cb.setEnabled(has_year)
        if not has_year:
            self._month_cb.blockSignals(True)
            self._month_cb.setCurrentIndex(0)
            self._month_cb.blockSignals(False)
            self._month = 0
        if hasattr(self, "_from_date"):
            sync_from_to(
                self._from_date, self._to_date, self._year, self._month, optional=True,
            )
        self._reset_and_load()

    def _on_month(self, _idx: int) -> None:
        self._month = int(self._month_cb.currentData() or 0)
        if hasattr(self, "_from_date"):
            sync_from_to(
                self._from_date, self._to_date, self._year, self._month, optional=True,
            )
        self._reset_and_load()

    def _clear_filters(self) -> None:
        self._year, self._month = clear_list_filters(
            search_edit=self._search_edit,
            year_cb=self._year_cb,
            month_cb=self._month_cb,
            from_edit=self._from_date,
            to_edit=self._to_date,
        )
        reset_feed_sort(self._sort_state)
        self._reset_and_load()


# ─────────────────────────────────────────────────────────────────────────────
#  Upload Browse sub-widget — one row per import batch
# ─────────────────────────────────────────────────────────────────────────────

class _ParkingCongoUploadBrowse(_UploadBrowseChromeMixin, QWidget):
    """Table of every Parking Congo import batch. Clicking a row drills into it."""

    upload_clicked = Signal(object)
    delete_clicked = Signal(object)
    bulk_delete_clicked = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._uploads: List[dict] = []
        self._build()

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)

        self._table = _make_table(_PCONGO_BROWSE_HEADERS)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.setColumnWidth(1, 180)
        self._table.setColumnWidth(2, 260)
        self._table.setColumnWidth(3, 80)
        self._table.setStyleSheet(_table_style())
        _bind_feed_columns(self._table, "pcongo_browse_act")
        self._finish_upload_browse_columns()
        self._table.setCursor(Qt.PointingHandCursor)
        self._table.cellClicked.connect(self._on_browse_cell_clicked)
        self._table.setContextMenuPolicy(Qt.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._on_menu)
        self._add_upload_browse_toolbar(vl)
        vl.addWidget(self._table, 1)

        hint = _lbl(
            "Click a row to open it · use Action or ribbon Delete to trash uploads.",
            size=11, color=_TM,
        )
        hint.setAlignment(Qt.AlignCenter)
        vl.addWidget(hint)

    def refresh(self) -> None:
        asyncio.ensure_future(self._load())

    async def _load(self) -> None:
        from tahmeed.services import accountant_service as svc
        _show_widget_loading(self, "Loading parking Congo uploads…")
        try:
            uploads = await svc.get_parking_congo_uploads()
            self._uploads = uploads
            self._fill(uploads)

        finally:
            _hide_widget_loading(self)

    def _fill(self, uploads: List[dict]) -> None:
        t = self._table
        t.setRowCount(0)
        for up in uploads:
            r = t.rowCount()
            t.insertRow(r)
            import_dt = up.get("import_date")
            date_str = (
                import_dt.strftime("%d %b %Y  %H:%M")
                if isinstance(import_dt, datetime)
                else (str(import_dt) if import_dt else "—")
            )
            count  = int(up.get("record_count", 0))
            min_d  = str(up.get("min_date", "") or "").strip()
            max_d  = str(up.get("max_date", "") or "").strip()
            date_range = f"{min_d[:10]} — {max_d[:10]}" if min_d else "—"

            t.setItem(r, 1, _cell(date_str))
            t.setItem(r, 2, _cell(up.get("source_filename") or "Unknown"))
            t.setItem(r, 3, _cell(f"{count:,}", align=Qt.AlignCenter | Qt.AlignVCenter))
            t.setItem(r, 4, _cell(date_range))
            self._put_upload_row_chrome(r)
            _finish_table_row(t, r)
        self._sync_bulk_delete_btn()

    def _on_menu(self, pos) -> None:
        row = self._table.rowAt(pos.y())
        if not (0 <= row < len(self._uploads)):
            return
        menu = apply_light_menu(QMenu(self))
        act = menu.addAction("Delete this upload")
        if menu.exec(self._table.viewport().mapToGlobal(pos)) == act:
            self.delete_clicked.emit(self._uploads[row])


# ─────────────────────────────────────────────────────────────────────────────
#  Upload Detail sub-widget — all records for one import batch
# ─────────────────────────────────────────────────────────────────────────────

class _ParkingCongoUploadDetail(_UploadDetailChromeMixin, _FeedExportMixin, QWidget):
    _export_title = "Parking Congo Upload"
    _export_filename = "ParkingCongo_Upload"
    _export_headers = _PCONGO_DETAIL_HEADERS
    _export_row_fn = staticmethod(_pcongo_export_row)
    _export_svc = "get_parking_congo_upload_records"
    _export_kind = "upload"

    """Full record table for a single Parking Congo upload batch."""

    back_requested = Signal()
    delete_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._upload_id = ""
        self._upload_doc: dict = {}
        self._search    = ""
        self._page      = 1
        self._page_size = 50
        self._total     = 0
        self._build()

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)

        self._add_upload_detail_nav(vl)
        self._add_upload_detail_filter_row(
            vl,
            placeholder="Search vehicle, ledger ID, type, cashier…",
            on_search=self._on_search,
            search_width=320,
        )

        self._table = _make_table(_PCONGO_DETAIL_HEADERS)
        self._sort_state = wire_feed_table_sort(
            self._table, PARKING_CONGO_DETAIL_SORT,
            default_field="transaction_date", default_asc=False,
            on_sort_changed=lambda _f, _a: self._go_page(1),
        )
        _bind_feed_columns(self._table, "pcongo")
        vl.addWidget(self._table, 1)

        self._totals = _TotalsBar([("count", "Records: ")])
        vl.addWidget(self._totals)

        self._pager = _PaginationBar()
        self._pager.page_changed.connect(self._go_page)
        self._pager.size_changed.connect(self._on_page_size)
        vl.addWidget(self._pager)

    def load_upload(self, upload_doc: dict) -> None:
        self._upload_doc = upload_doc
        self._upload_id = str(upload_doc.get("_id") or "")
        filename  = upload_doc.get("source_filename") or "Unknown file"
        count     = int(upload_doc.get("record_count", 0))
        import_dt = upload_doc.get("import_date")
        date_str  = (
            import_dt.strftime("%d %b %Y")
            if isinstance(import_dt, datetime) else ""
        )
        self._crumb_lbl.setText(f"Uploads  ›  {filename}")
        self._info_lbl.setText(
            f"{filename}   •   {count:,} records   •   {date_str}"
        )
        self._totals.set_total("count", count, "")

        self._search = ""
        self._search_edit.blockSignals(True)
        self._search_edit.setText("")
        self._search_edit.blockSignals(False)
        self._page = 1
        asyncio.ensure_future(self._load())

    async def _load(self) -> None:
        from tahmeed.services import accountant_service as svc
        if not self._upload_id:
            return
        self._begin_feed_loading("Loading upload records…")
        try:
            skip = (self._page - 1) * self._page_size
            recs, total = await asyncio.gather(
                svc.get_parking_congo_upload_records(
                    self._upload_id, self._search, self._page_size, skip,
                    **sort_kw(self._sort_state),
                ),
                svc.count_parking_congo_upload_records(self._upload_id, self._search),
            )
            self._total = total
            self._fill_table(recs)
            self._pager.set_total(total, self._page_size, self._page)
            self._totals.set_total("count", total, "")

        finally:
            self._end_feed_loading()

    def _fill_table(self, recs: List[dict]) -> None:
        t = self._table
        t.setRowCount(0)
        for rec in recs:
            r = t.rowCount()
            t.insertRow(r)
            _pcongo_fill_detail_row(t, r, rec)

    def _on_search(self, text: str) -> None:
        self._search = text
        self._page   = 1
        asyncio.ensure_future(self._load())

    def _go_page(self, page: int) -> None:
        self._page = page
        asyncio.ensure_future(self._load())

    def _on_page_size(self, size: int) -> None:
        self._page_size = size
        self._page      = 1
        asyncio.ensure_future(self._load())


# ─────────────────────────────────────────────────────────────────────────────
#  Deposited sub-widget — all Parking Congo deposit credits
# ─────────────────────────────────────────────────────────────────────────────

_PCONGO_DEPOSIT_HEADERS = [
    "PAYMENT DATE", "LEDGER ID", "AMOUNT", "RUNNING BAL",
    "CASHIER", "DETAILS", "SOURCE FILE", "UPLOAD DATE",
]


class _ParkingCongoDeposited(_LiftedFiltersMixin, _FeedExportMixin, QWidget):
    _export_title = "Parking Congo Deposits"
    _export_filename = "ParkingCongo_Deposits"
    _export_headers = _PCONGO_DEPOSIT_HEADERS
    _export_row_fn = staticmethod(_pcongo_deposit_export_row)
    _export_svc = "get_parking_congo_deposits"
    _export_kind = "deposits"

    """List of deposit credits with From/To filters; click opens the upload."""

    open_upload = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._search  = ""
        self._loaded  = 0
        self._total   = 0
        self._loading = False
        self._rows: List[dict] = []
        self._build()

    def _build_filter_controls(self) -> None:
        """Create filter widgets for the parent chrome bar (not laid out here)."""
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Search ledger ID, cashier, details, file…")
        self._search_edit.setMinimumWidth(220)
        self._search_edit.setMaximumWidth(320)
        self._search_edit.setStyleSheet(_input_ss())
        self._search_edit.textChanged.connect(self._on_search)

        self._date_host = QWidget()
        self._date_host.setStyleSheet("background:transparent;")
        date_hl = QHBoxLayout(self._date_host)
        date_hl.setContentsMargins(0, 0, 0, 0)
        date_hl.setSpacing(8)
        self._from_date, self._to_date = add_from_to_editors(
            date_hl, self._reset_and_load, input_ss=_input_ss(), lbl_factory=_lbl,
            optional=True,
        )
        self._register_chrome_filters(self._search_edit, self._date_host)

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        self._build_filter_controls()
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(6)

        hint = _lbl(
            "Account deposits from the Congo ledger (credits, not trucks). "
            "Click a row to open the upload batch it came from.",
            size=11, color=_TM,
        )
        hint.setWordWrap(True)
        vl.addWidget(hint)

        self._table = _make_table(_PCONGO_DEPOSIT_HEADERS)
        _bind_feed_columns(self._table, "pcongo_deposits")
        self._table.setCursor(Qt.PointingHandCursor)
        self._table.cellClicked.connect(self._on_row_clicked)
        self._table.verticalScrollBar().valueChanged.connect(self._on_scroll)
        vl.addWidget(self._table, 1)

        self._status_lbl = _lbl("", size=11, color=_TM)
        self._status_lbl.setAlignment(Qt.AlignCenter)
        vl.addWidget(self._status_lbl)

    def refresh(self) -> None:
        self._reset_and_load()

    def _date_kw(self) -> dict:
        df, dt = read_from_to(self._from_date, self._to_date, optional=True)
        return {"date_from": df, "date_to": dt}

    def _reset_and_load(self) -> None:
        self._loaded = 0
        self._total = 0
        self._rows = []
        self._table.setRowCount(0)
        asyncio.ensure_future(self._load_initial())

    def _update_status(self) -> None:
        if self._loading:
            suffix = "  •  Loading…"
        elif self._loaded >= self._total:
            suffix = ""
        else:
            suffix = "  •  Scroll down for more"
        self._status_lbl.setText(
            f"Showing {self._loaded:,} of {self._total:,}{suffix}"
        )

    async def _load_initial(self) -> None:
        if self._loading:
            return
        self._loading = True
        self._begin_feed_loading()
        self._update_status()
        try:
            from tahmeed.services import accountant_service as svc
            try:
                recs, total = await asyncio.gather(
                    svc.get_parking_congo_deposits(
                        self._search, limit=_PCONGO_SCROLL_CHUNK, skip=0, **self._date_kw(),
                    ),
                    svc.count_parking_congo_deposits(self._search, **self._date_kw()),
                )
            except Exception:
                self._status_lbl.setText("Failed to load deposits.")
                return

            self._total = total
            self._append_rows(recs)
            self._loaded = len(recs)
            self._update_status()

        finally:
            self._loading = False
            self._end_feed_loading()

    async def _load_more(self) -> None:
        if self._loading or self._loaded >= self._total:
            return
        self._loading = True
        self._update_status()
        from tahmeed.services import accountant_service as svc
        try:
            recs = await svc.get_parking_congo_deposits(
                self._search, limit=_PCONGO_SCROLL_CHUNK, skip=self._loaded, **self._date_kw(),
            )
        except Exception:
            self._loading = False
            self._update_status()
            return
        if recs:
            self._append_rows(recs)
            self._loaded += len(recs)
        self._loading = False
        self._update_status()

    def _append_rows(self, recs: List[dict]) -> None:
        for rec in recs:
            self._rows.append(rec)
            r = self._table.rowCount()
            self._table.insertRow(r)
            amt_str = str(rec.get("amount", "") or "")
            try:
                amt_display = _fmt_num(float(amt_str), "", 2)
            except (ValueError, TypeError):
                amt_display = amt_str or "—"
            import_dt = rec.get("import_date")
            upload_str = (
                import_dt.strftime("%d %b %Y  %H:%M")
                if isinstance(import_dt, datetime)
                else (str(import_dt) if import_dt else "—")
            )
            vals = [
                str(rec.get("payment_date", "") or ""),
                str(rec.get("ledger_id", "") or ""),
                amt_display,
                str(rec.get("running_bal", "") or ""),
                str(rec.get("cashier", "") or ""),
                str(rec.get("transaction_details", "") or ""),
                str(rec.get("source_filename", "") or ""),
                upload_str,
            ]
            aligns = [
                Qt.AlignLeft | Qt.AlignVCenter,
                Qt.AlignLeft | Qt.AlignVCenter,
                Qt.AlignRight | Qt.AlignVCenter,
                Qt.AlignRight | Qt.AlignVCenter,
                Qt.AlignLeft | Qt.AlignVCenter,
                Qt.AlignLeft | Qt.AlignVCenter,
                Qt.AlignLeft | Qt.AlignVCenter,
                Qt.AlignLeft | Qt.AlignVCenter,
            ]
            for c, (val, aln) in enumerate(zip(vals, aligns)):
                color = _GREEN if c in (1, 2) else _T1
                item = _cell(val, align=aln, color=color)
                self._table.setItem(r, c, item)
            _finish_table_row(self._table, r, bg=_GREEN_L)

    def _on_scroll(self, value: int) -> None:
        bar = self._table.verticalScrollBar()
        if bar.maximum() <= 0:
            return
        if value >= bar.maximum() - 24:
            asyncio.ensure_future(self._load_more())

    def _on_search(self, text: str) -> None:
        self._search = text
        self._reset_and_load()

    def _clear_filters(self) -> None:
        self._search_edit.blockSignals(True)
        self._search_edit.setText("")
        self._search_edit.blockSignals(False)
        self._search = ""
        sync_from_to(self._from_date, self._to_date, 0, 0, optional=True)
        self._reset_and_load()

    def _on_row_clicked(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._rows):
            self.open_upload.emit(self._rows[row])


# ─────────────────────────────────────────────────────────────────────────────
#  2. ParkingCongoWidget — master/detail shell
# ─────────────────────────────────────────────────────────────────────────────

class ParkingCongoWidget(_FeedRibbonPageMixin, QWidget):
    """
    Parking Congo main page.

    All Entries tab: every record across uploads with month/year filters and
    infinite scroll.  Uploads tab: batch browse list; clicking a row drills
    into the per-record detail view for that upload.  Deposited: deposit
    credits with date filters.  Skipped: unknown trucks parked for follow-up.

    Chrome: title + QB-style ribbon + filters left / tabs right (no totals).
    """

    _ribbon_uploads_tab = 1
    _ribbon_filter_tab_indexes = {0, 2}

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # Dashboard shows this shell first, then schedule_call(refresh) so the
        # tab switch is instant — do not load data inside __init__.
        self._build()

    def _build(self) -> None:
        from tahmeed.ui.widgets.feed_ribbon_toolbar import FeedRibbonToolbar

        self.setStyleSheet(f"background:{_BG};")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(16, 12, 16, 12)
        vl.setSpacing(8)

        vl.addWidget(_PageHeader("Parking Congo", "mdi.parking"))

        self._ribbon = FeedRibbonToolbar(
            import_label="Import from\nCongo Ledger",
            import_tip="Import Congo ledger spreadsheet",
        )
        self._wire_feed_ribbon()
        vl.addWidget(self._ribbon)

        self._tabs = _SegmentTabBar(
            ["All Entries", "Uploads", "Deposited", "Skipped"], stretch=False,
        )
        chrome, self._chrome_filters = _make_feed_chrome_bar(self._tabs)
        vl.addWidget(chrome)

        self._main_stack = QStackedWidget()
        self._main_stack.setStyleSheet("background:transparent;")

        self._all_entries = _ParkingCongoAllEntries()
        self._main_stack.addWidget(self._all_entries)

        self._upload_host = QWidget()
        self._upload_host.setStyleSheet("background:transparent;")
        self._upload_host_vl = QVBoxLayout(self._upload_host)
        self._upload_host_vl.setContentsMargins(0, 0, 0, 0)
        self._upload_host_vl.setSpacing(0)
        self._upload_stack: QStackedWidget | None = None
        self._browse = None
        self._detail = None
        self._main_stack.addWidget(self._upload_host)

        self._deposited_host = QWidget()
        self._deposited_host.setStyleSheet("background:transparent;")
        self._deposited_host_vl = QVBoxLayout(self._deposited_host)
        self._deposited_host_vl.setContentsMargins(0, 0, 0, 0)
        self._deposited = None
        self._main_stack.addWidget(self._deposited_host)

        self._skipped_host = QWidget()
        self._skipped_host.setStyleSheet("background:transparent;")
        self._skipped_host_vl = QVBoxLayout(self._skipped_host)
        self._skipped_host_vl.setContentsMargins(0, 0, 0, 0)
        self._skipped = None
        self._main_stack.addWidget(self._skipped_host)

        self._tabs.tab_changed.connect(self._on_main_tab)
        vl.addWidget(self._main_stack, 1)
        self._sync_chrome_for_tab(0)
        _schedule_skipped_badge(self._tabs, 3, "parking_congo")

    def _ensure_uploads(self) -> None:
        if self._browse is not None:
            return
        self._upload_stack = QStackedWidget()
        self._upload_stack.setStyleSheet("background:transparent;")
        self._browse = _ParkingCongoUploadBrowse()
        self._browse.upload_clicked.connect(self._show_detail)
        self._browse.delete_clicked.connect(self._on_delete_upload)
        self._browse.bulk_delete_clicked.connect(self._on_bulk_delete_uploads)
        self._upload_stack.addWidget(self._browse)
        self._detail = _ParkingCongoUploadDetail()
        self._detail.back_requested.connect(self._show_browse)
        self._detail.delete_requested.connect(self._on_delete_upload)
        self._upload_stack.addWidget(self._detail)
        self._upload_host_vl.addWidget(self._upload_stack, 1)

    def _ensure_deposited(self) -> None:
        if self._deposited is not None:
            return
        self._deposited = _ParkingCongoDeposited()
        self._deposited.open_upload.connect(self._open_deposit_upload)
        self._deposited_host_vl.addWidget(self._deposited, 1)

    def _ensure_skipped(self) -> None:
        if self._skipped is not None:
            return
        from tahmeed.ui.accountant.skipped_trucks_tab import SkippedTrucksTab
        self._skipped = SkippedTrucksTab("parking_congo")
        _bind_skipped_segment_badge(
            self._tabs, 3, self._skipped, feed_key="parking_congo"
        )
        self._skipped_host_vl.addWidget(self._skipped, 1)

    def _on_main_tab(self, idx: int) -> None:
        if idx == 1:
            self._ensure_uploads()
        elif idx == 2:
            self._ensure_deposited()
        elif idx == 3:
            self._ensure_skipped()
        self._main_stack.setCurrentIndex(idx)
        self._sync_chrome_for_tab(idx)
        if idx == 1:
            self._show_browse()
        elif idx == 2 and self._deposited is not None:
            self._deposited.refresh()
        elif idx == 3 and self._skipped is not None:
            self._skipped.refresh()

    def refresh(self) -> None:
        self._all_entries.refresh()

    def _show_browse(self) -> None:
        self._ensure_uploads()
        assert self._upload_stack is not None and self._browse is not None
        self._upload_stack.setCurrentIndex(0)
        self._browse.refresh()
        self._sync_upload_chrome()

    def _show_detail(self, upload_doc: dict) -> None:
        self._ensure_uploads()
        assert self._upload_stack is not None and self._detail is not None
        self._tabs.set_index(1, emit=False)
        self._main_stack.setCurrentIndex(1)
        self._upload_stack.setCurrentIndex(1)
        self._detail.load_upload(upload_doc)
        self._sync_upload_chrome()

    def _open_deposit_upload(self, deposit_rec: dict) -> None:
        upload_id = str(deposit_rec.get("upload_id") or "")
        if not upload_id:
            QMessageBox.information(
                self, "Deposit", "This deposit has no linked upload batch.",
            )
            return
        asyncio.ensure_future(self._goto_upload(upload_id, deposit_rec))

    async def _goto_upload(self, upload_id: str, deposit_rec: dict) -> None:
        from tahmeed.services import accountant_service as svc
        try:
            upload_doc = await svc.get_parking_congo_upload_by_id(upload_id)
        except Exception as exc:
            QMessageBox.critical(self, "Upload", str(exc))
            return
        if not upload_doc:
            # Fallback from deposit fields so navigation still works
            upload_doc = {
                "_id": upload_id,
                "source_filename": deposit_rec.get("source_filename") or "Unknown",
                "import_date": deposit_rec.get("import_date"),
                "record_count": 0,
            }
        self._show_detail(upload_doc)

    def _download_template(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Import Template",
            "Parking_Congo_Import_Template.xlsx",
            "Excel Files (*.xlsx)",
        )
        if not path:
            return
        try:
            _write_xlsx_template(path, "", _PCONGO_TEMPLATE_HEADERS)
            QMessageBox.information(
                self, "Template Saved",
                f"Empty template saved to:\n{path}\n\n"
                "Fill in your data using the column headers shown, then import the file.",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Template Error", str(exc))

    def _open_import(self) -> None:
        from tahmeed.services import accountant_service as svc
        dlg = ImportDialog(
            feed_type="parking_congo",
            dedup_key="ledger_id",
            preview_headers=_PCONGO_DETAIL_HEADERS,
            col_map=_PCONGO_COL_MAP,
            save_fn=svc.save_imported_feed,
            exist_fn=lambda keys: svc.get_existing_feed_keys(keys, "parking_congo"),
            auto_header_row=True,
            template_title="",
            template_headers=_PCONGO_TEMPLATE_HEADERS,
            template_filename="Parking_Congo_Import_Template.xlsx",
            parent=self,
        )
        dlg.imported.connect(self._on_imported)
        dlg.exec()

    def _on_imported(self, n: int) -> None:
        skipped = int(getattr(self.sender(), "_last_skipped", 0) or 0)
        msg = f"Imported {n:,} new records."
        if skipped:
            msg += f"\n{skipped:,} parked in Skipped for follow-up."
        QMessageBox.information(self, "Import Complete", msg)
        self._all_entries.refresh()
        self._ensure_deposited()
        if self._deposited is not None:
            self._deposited.refresh()
        self._show_browse()
        if skipped:
            self._ensure_skipped()
            self._tabs.set_index(3)
            if self._skipped is not None:
                self._skipped.refresh()
        else:
            self._tabs.set_index(1)

    def _on_delete_upload(self, upload_doc: dict) -> None:
        from tahmeed.ui.accountant.feed_upload_actions import confirm_move_upload_to_trash
        upload_id = str(upload_doc.get("_id") or "")
        if not upload_id:
            return
        filename = str(upload_doc.get("source_filename") or "Unknown file")
        count = int(upload_doc.get("record_count", 0))
        if not confirm_move_upload_to_trash(self, filename=filename, count=count):
            return
        from tahmeed.ui.async_utils import schedule_coro
        schedule_coro(self._delete_upload(upload_id, filename))

    async def _delete_upload(self, upload_id: str, filename: str = "") -> None:
        from tahmeed.ui.accountant.feed_upload_actions import soft_delete_upload_with_undo

        def _done() -> None:
            self._all_entries.refresh()
            self._ensure_deposited()
            if self._deposited is not None:
                self._deposited.refresh()
            self._show_browse()

        await soft_delete_upload_with_undo(
            self,
            feed_slug="parking-congo",
            upload_id=upload_id,
            filename=filename,
            on_done=_done,
        )


    def _on_bulk_delete_uploads(self, docs: list) -> None:
        def _done() -> None:
            self._all_entries.refresh()
            self._ensure_deposited()
            if self._deposited is not None:
                self._deposited.refresh()
            self._show_browse()

        _start_bulk_upload_delete(
            self,
            docs,
            feed_slug="parking-congo",
            on_done=_done,
        )

# ═══════════════════════════════════════════════════════════════════════════════
#  3. CongoExpensesWidget  — Excel import (last sheet), upload browse + detail
# ═══════════════════════════════════════════════════════════════════════════════

_CONGO_HEADERS = [
    "S/NO", "DATE", "LPO NO", "TRUCK NO", "DESCRIPTION", "AMOUNT (USD)",
]

_CONGO_BROWSE_HEADERS = upload_browse_headers([
    "UPLOAD DATE", "FILE NAME", "SHEET", "RECORDS", "BALANCE (USD)", "DATE RANGE",
])


def _report_parse_progress(
    progress: Optional[Callable[[str, int, int], None]],
    message: str,
    value: int,
    maximum: int,
) -> None:
    """Optional determinate progress hook for Excel parse (UploadBusy)."""
    if progress is not None:
        progress(message, value, maximum)


def _parse_congo_sheet(ws) -> List[dict]:
    """Parse one Congo Expenses worksheet into row dicts."""
    rows = list(ws.iter_rows(values_only=True))
    if len(rows) < 2:
        return []

    records: List[dict] = []
    for row_idx, row in enumerate(rows[1:], start=2):
        if not any(c is not None for c in row):
            continue

        s_no        = row[0] if len(row) > 0 else None
        dt          = row[1] if len(row) > 1 else None
        lpo         = row[2] if len(row) > 2 else None
        truck       = row[3] if len(row) > 3 else None
        description = row[4] if len(row) > 4 else None
        amount      = row[5] if len(row) > 5 else None

        desc_str = str(description).strip() if description is not None else ""
        if desc_str.upper() == "TOTAL":
            continue

        try:
            amt = float(amount) if amount is not None else 0.0
        except (TypeError, ValueError):
            amt = 0.0

        expense_date = parse_excel_date(dt)
        date_str = (
            format_excel_date(expense_date, "%d %b %Y")
            if expense_date is not None
            else (str(dt).strip() if dt is not None else "")
        )

        lpo_str   = str(lpo).strip() if lpo is not None else ""
        truck_str = str(truck).strip() if truck is not None else ""

        serial_no: Optional[int] = None
        if s_no is not None and str(s_no).strip():
            try:
                serial_no = int(float(s_no))
            except (TypeError, ValueError):
                serial_no = None

        records.append({
            "serial_no":    serial_no,
            "date_str":     date_str,
            "expense_date": expense_date,
            "lpo_no":       lpo_str,
            "truck_no":     truck_str,
            "description":  desc_str,
            "amount_usd":   amt,
            "is_advance":   serial_no is None,
            "row_index":    row_idx,
        })

    return records


def _parse_congo_last_sheet(
    path: str,
    progress: Optional[Callable[[str, int, int], None]] = None,
) -> Tuple[str, List[dict]]:
    """Read only the last worksheet from a Congo Expenses workbook."""
    if not _HAS_OPENPYXL:
        raise RuntimeError("openpyxl is required to import Congo Expenses Excel files.")

    _report_parse_progress(progress, "Opening workbook…", 0, 2)
    wb = openpyxl.load_workbook(path, data_only=True)
    if not wb.sheetnames:
        _report_parse_progress(progress, "No sheets found", 2, 2)
        return "", []

    sheet_name = wb.sheetnames[-1]
    _report_parse_progress(progress, f"Parsing sheet: {sheet_name}", 1, 2)
    records = _parse_congo_sheet(wb[sheet_name])
    _report_parse_progress(
        progress,
        f"Read {len(records):,} rows from {sheet_name}",
        2,
        2,
    )
    return sheet_name, records


def _parse_congo_all_sheets(
    path: str,
    progress: Optional[Callable[[str, int, int], None]] = None,
) -> List[dict]:
    """Parse every worksheet in a Congo Expenses workbook."""
    if not _HAS_OPENPYXL:
        raise RuntimeError("openpyxl is required to import Congo Expenses Excel files.")

    _report_parse_progress(progress, "Opening workbook…", 0, 1)
    wb = openpyxl.load_workbook(path, data_only=True)
    names = list(wb.sheetnames)
    n = max(1, len(names))
    _report_parse_progress(progress, f"Loaded {len(names):,} sheet(s)…", 0, n)
    batches: List[dict] = []
    for i, sheet_name in enumerate(names):
        records = _parse_congo_sheet(wb[sheet_name])
        if records:
            batches.append({"sheet_label": sheet_name, "records": records})
        _report_parse_progress(
            progress,
            f"Parsing sheet {i + 1:,} of {len(names):,}: {sheet_name}",
            i + 1,
            n,
        )
    return batches


def _congo_fill_row(t: QTableWidget, r: int, rec: dict) -> None:
    """Populate one Congo Expenses row — same signed-amount styling as Kimvi."""
    serial = rec.get("serial_no")
    amt    = rec.get("amount_usd", 0)
    try:
        amt_f = float(amt) if amt is not None else 0.0
    except (TypeError, ValueError):
        amt_f = 0.0

    is_in   = amt_f < 0
    row_bg  = _CREDIT_ROW_BG if is_in else _stripe_bg(r)
    amt_clr = _CREDIT_FG if is_in else _T1

    t.setItem(r, 0, _cell("—" if serial is None else str(serial)))
    t.setItem(r, 1, _cell(rec.get("date_str", "")))
    t.setItem(r, 2, _cell(rec.get("lpo_no", "")))
    t.setItem(r, 3, _cell(rec.get("truck_no", "")))
    t.setItem(r, 4, _cell(rec.get("description", "")))
    t.setItem(r, 5, _cell(
        _kimvi_fmt_amount(amt_f),
        color=amt_clr,
        align=Qt.AlignRight | Qt.AlignVCenter,
    ))
    _apply_row_bg(t, r, row_bg)
    t.setRowHeight(r, _ROW_H)


_RIBBON_KPI_ICON = 20  # match ribbon tool icons (~22px)
_RIBBON_KPI_FONT = "11px"


def _ribbon_kpi_row(
    icon: str, text: str, *, color: str, weight: int = 600,
) -> Tuple[QWidget, QLabel]:
    """One icon + label row for the ribbon far-right totals stack."""
    row = QWidget()
    row.setStyleSheet("background:transparent;")
    hl = QHBoxLayout(row)
    hl.setContentsMargins(0, 0, 0, 0)
    hl.setSpacing(6)
    ico = QLabel()
    ico.setFixedSize(_RIBBON_KPI_ICON, _RIBBON_KPI_ICON)
    ico.setStyleSheet("background:transparent;")
    try:
        ico.setPixmap(
            qta.icon(icon, color=color).pixmap(_RIBBON_KPI_ICON, _RIBBON_KPI_ICON)
        )
    except Exception:
        pass
    lbl = QLabel(text)
    lbl.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    lbl.setStyleSheet(
        f"color:{color};font-size:{_RIBBON_KPI_FONT};font-weight:{weight};"
        "font-family:'Segoe UI';background:transparent;padding:0;margin:0;"
    )
    hl.addWidget(ico, 0, Qt.AlignVCenter)
    hl.addWidget(lbl, 0, Qt.AlignVCenter)
    return row, lbl


def _make_chrome_money_kpi(currency: str = "USD") -> Tuple[QWidget, QLabel, QLabel, QLabel]:
    """Compact 3-row Money In / Out / Balance for the ribbon far-right slot."""
    wrap = QWidget()
    wrap.setStyleSheet("background:transparent;")
    wrap.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
    vl = QVBoxLayout(wrap)
    vl.setContentsMargins(8, 2, 4, 2)
    vl.setSpacing(2)
    in_row, in_lbl = _ribbon_kpi_row(
        "mdi.arrow-down-bold", f"In {currency} —", color=_GREEN, weight=700,
    )
    out_row, out_lbl = _ribbon_kpi_row(
        "mdi.arrow-up-bold", f"Out {currency} —", color=_T2, weight=600,
    )
    bal_row, bal_lbl = _ribbon_kpi_row(
        "mdi.scale-balance", f"Bal {currency} —", color=_T1, weight=700,
    )
    for lbl in (in_lbl, out_lbl, bal_lbl):
        lbl._chrome_kpi = True  # type: ignore[attr-defined]
    vl.addWidget(in_row)
    vl.addWidget(out_row)
    vl.addWidget(bal_row)
    return wrap, in_lbl, out_lbl, bal_lbl


def _set_congo_summary(in_lbl: QLabel, out_lbl: QLabel, bal_lbl: QLabel,
                       money_in: float, money_out: float) -> None:
    balance = money_in + money_out
    compact = bool(getattr(in_lbl, "_chrome_kpi", False))
    if compact:
        in_lbl.setText(f"In USD {_kimvi_fmt_amount(money_in)}")
        out_lbl.setText(f"Out USD {_kimvi_fmt_amount(money_out)}")
        bal_lbl.setText(f"Bal USD {_kimvi_fmt_amount(balance)}")
        bal_size = _RIBBON_KPI_FONT
    else:
        in_lbl.setText(f"Money In: USD {_kimvi_fmt_amount(money_in)}")
        out_lbl.setText(f"Money Out: USD {_kimvi_fmt_amount(money_out)}")
        bal_lbl.setText(f"Balance: USD {_kimvi_fmt_amount(balance)}")
        bal_size = "12px"
    bal_color = _CREDIT_FG if balance < 0 else (_RED if balance > 0 else _T1)
    bal_lbl.setStyleSheet(
        f"color:{bal_color};font-size:{bal_size};font-weight:700;"
        "font-family:'Segoe UI';background:transparent;padding:0;margin:0;"
    )


class _CongoEntriesBase(_LiftedFiltersMixin, _FeedExportMixin, QWidget):
    _export_title = "Congo Expenses"
    _export_filename = "CongoExpenses"
    _export_headers = _CONGO_HEADERS
    _export_row_fn = staticmethod(_congo_export_row)
    _export_svc = "get_congo_all_records"

    """Shared flat-list view for Congo All Entries / Money In / Called Out tabs."""

    def __init__(
        self,
        money_in_only: bool = False,
        called_out_only: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._money_in_only = money_in_only
        self._called_out_only = called_out_only
        self._search  = ""
        self._year    = 0
        self._month   = 0
        self._loaded  = 0
        self._total   = 0
        self._loading = False
        self._build()

    def _build_filter_controls(self) -> None:
        """Create filter widgets for the parent chrome bar (not laid out here)."""
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Search LPO, truck, description, date…")
        self._search_edit.setMinimumWidth(220)
        self._search_edit.setMaximumWidth(320)
        self._search_edit.setStyleSheet(_input_ss())
        self._search_edit.textChanged.connect(self._on_search)

        self._year_cb = QComboBox()
        self._year_cb.addItem("All Years", 0)
        self._year_cb.setFixedWidth(110)
        self._year_cb.setStyleSheet(_input_ss())
        self._year_cb.currentIndexChanged.connect(self._on_year)

        self._month_cb = QComboBox()
        for label, val in _TOLL_MONTHS:
            self._month_cb.addItem(label, val)
        self._month_cb.setFixedWidth(130)
        self._month_cb.setStyleSheet(_input_ss())
        self._month_cb.setEnabled(False)
        self._month_cb.currentIndexChanged.connect(self._on_month)

        self._date_host = QWidget()
        self._date_host.setStyleSheet("background:transparent;")
        date_hl = QHBoxLayout(self._date_host)
        date_hl.setContentsMargins(0, 0, 0, 0)
        date_hl.setSpacing(8)
        self._from_date, self._to_date = add_from_to_editors(
            date_hl, self._reset_and_load, input_ss=_input_ss(), lbl_factory=_lbl,
            optional=True,
        )
        self._register_chrome_filters(
            self._search_edit, self._year_cb, self._month_cb, self._date_host,
        )

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        self._build_filter_controls()
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(6)

        self._summary_frame, self._in_lbl, self._out_lbl, self._bal_lbl = (
            _make_chrome_money_kpi("USD")
        )
        self._register_chrome_summary(self._summary_frame)

        self._table = _make_kimvi_table(_CONGO_HEADERS)
        self._table.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self._sort_state = wire_feed_table_sort(
            self._table, CONGO_SORT,
            default_field="expense_date", default_asc=False,
            on_sort_changed=_feed_sort_reload(self),
        )
        _bind_feed_columns(self._table, "congo")
        vl.addWidget(self._table, 1)

        self._status_lbl = _lbl("", size=11, color=_TM)
        self._status_lbl.setAlignment(Qt.AlignCenter)
        vl.addWidget(self._status_lbl)

    def refresh(self) -> None:
        asyncio.ensure_future(self._reload_years_and_data())

    async def _reload_years_and_data(self) -> None:
        from tahmeed.services import accountant_service as svc
        # Overlay before the years query so the tab never looks idle/blank.
        self._begin_feed_loading()
        try:
            years = await svc.get_congo_available_years()
        except Exception:
            years = []
        self._year = _populate_year_combo(self._year_cb, years, self._year)
        if self._year <= 0:
            self._month = 0
            self._month_cb.blockSignals(True)
            self._month_cb.setCurrentIndex(0)
            self._month_cb.setEnabled(False)
            self._month_cb.blockSignals(False)
        self._reset_and_load()

    def _effective_month(self) -> int:
        return self._month if self._year > 0 else 0

    def _reset_and_load(self) -> None:
        self._loaded = 0
        self._total = 0
        self._table.setRowCount(0)
        asyncio.ensure_future(self._load_initial())

    def _update_status(self) -> None:
        if self._loading:
            suffix = "  •  Loading…"
        elif self._loaded >= self._total:
            suffix = ""
        else:
            suffix = "  •  Scroll down for more"
        self._status_lbl.setText(
            f"Showing {self._loaded:,} of {self._total:,}{suffix}"
        )

    async def _load_initial(self) -> None:
        if self._loading:
            return
        self._loading = True
        self._begin_feed_loading()
        self._update_status()
        try:
            from tahmeed.services import accountant_service as svc
            month = self._effective_month()
            try:
                totals, recs, total = await asyncio.gather(
                    svc.get_congo_all_totals(
                        self._search, self._year, month,
                        **self._amount_filter_kw(), **self._date_kw(),
                    ),
                    svc.get_congo_all_records(
                        self._search, self._year, month,
                        **self._amount_filter_kw(),
                        limit=_SCROLL_CHUNK, skip=0, **self._date_kw(), **sort_kw(self._sort_state),
                    ),
                    svc.count_congo_all_records(
                        self._search, self._year, month,
                        **self._amount_filter_kw(), **self._date_kw(),
                    ),
                )
            except Exception:
                self._status_lbl.setText("Failed to load records.")
                return

            self._total = total
            self._append_rows(recs)
            self._loaded = len(recs)
            _set_congo_summary(
                self._in_lbl, self._out_lbl, self._bal_lbl,
                float(totals.get("money_in", 0)),
                float(totals.get("money_out", 0)),
            )
            self._update_status()

        finally:
            self._loading = False
            self._end_feed_loading()

    async def _load_more(self) -> None:
        if self._loading or self._loaded >= self._total:
            return
        self._loading = True
        self._update_status()
        from tahmeed.services import accountant_service as svc
        month = self._effective_month()
        try:
            recs = await svc.get_congo_all_records(
                self._search, self._year, month,
                **self._amount_filter_kw(),
                limit=_SCROLL_CHUNK, skip=self._loaded, **self._date_kw(), **sort_kw(self._sort_state),
            )
        except Exception:
            self._loading = False
            self._update_status()
            return
        if recs:
            self._append_rows(recs)
            self._loaded += len(recs)
        self._loading = False
        self._update_status()

    def _append_rows(self, recs: List[dict]) -> None:
        for rec in recs:
            r = self._table.rowCount()
            self._table.insertRow(r)
            _congo_fill_row(self._table, r, rec)

    def _on_scroll(self, value: int) -> None:
        bar = self._table.verticalScrollBar()
        if bar.maximum() <= 0:
            return
        if value >= bar.maximum() - 24:
            asyncio.ensure_future(self._load_more())

    def _on_search(self, text: str) -> None:
        self._search = text
        self._reset_and_load()

    def _date_kw(self) -> dict:
        if not hasattr(self, "_from_date"):
            return {}
        df, dt = read_from_to(self._from_date, self._to_date, optional=True)
        return {"date_from": df, "date_to": dt}

    def _amount_filter_kw(self) -> dict:
        return {
            "money_in_only": self._money_in_only,
            "called_out_only": self._called_out_only,
        }

    def _on_year(self, _idx: int) -> None:
        self._year = int(self._year_cb.currentData() or 0)
        has_year = self._year > 0
        self._month_cb.setEnabled(has_year)
        if not has_year:
            self._month_cb.blockSignals(True)
            self._month_cb.setCurrentIndex(0)
            self._month_cb.blockSignals(False)
            self._month = 0
        if hasattr(self, "_from_date"):
            sync_from_to(
                self._from_date, self._to_date, self._year, self._month, optional=True,
            )
        self._reset_and_load()

    def _on_month(self, _idx: int) -> None:
        self._month = int(self._month_cb.currentData() or 0)
        if hasattr(self, "_from_date"):
            sync_from_to(
                self._from_date, self._to_date, self._year, self._month, optional=True,
            )
        self._reset_and_load()

    def _clear_filters(self) -> None:
        self._year, self._month = clear_list_filters(
            search_edit=self._search_edit,
            year_cb=self._year_cb,
            month_cb=self._month_cb,
            from_edit=self._from_date,
            to_edit=self._to_date,
        )
        reset_feed_sort(self._sort_state)
        self._reset_and_load()


class _CongoAllEntries(_CongoEntriesBase):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent=parent)


class _CongoMoneyInEntries(_CongoEntriesBase):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(money_in_only=True, parent=parent)


class _CongoCalledOutEntries(_CongoEntriesBase):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(called_out_only=True, parent=parent)


class CongoImportDialog(QDialog):
    """Import the last worksheet from a Congo Expenses workbook."""

    imported = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._upload_id       = str(uuid.uuid4())
        self._source_filename = ""
        self._sheet_label     = ""
        self._records: List[dict] = []
        self._already_exists  = False

        self.setWindowTitle("Import — Congo Expenses")
        self.setMinimumWidth(720)
        self.setStyleSheet(f"background:{_WHITE};")
        self._build()

    def _build(self) -> None:
        vl = QVBoxLayout(self)
        vl.setSpacing(12)
        vl.setContentsMargins(20, 20, 20, 20)

        hint = _lbl(
            "Only the last sheet in the workbook will be imported "
            "(one LPO period per upload).",
            size=12, color=_T2,
        )
        vl.addWidget(hint)

        self._drop = _DropZone()
        self._drop.file_dropped.connect(self._on_file)
        vl.addWidget(self._drop)

        self._browse_row = QWidget()
        self._browse_row.setStyleSheet("background:transparent;")
        brl = QHBoxLayout(self._browse_row)
        brl.setContentsMargins(0, 0, 0, 0)
        browse_btn = _btn("Browse File", "mdi.folder-open-outline", primary=False)
        browse_btn.clicked.connect(self._browse)
        brl.addStretch()
        brl.addWidget(browse_btn)
        vl.addWidget(self._browse_row)

        self._stats_lbl = _lbl("No file loaded.", size=12, color=_T2)
        vl.addWidget(self._stats_lbl)
        vl.addWidget(_hsep())

        preview_title = _lbl("Preview (first 10 rows)", size=12, weight=600)
        vl.addWidget(preview_title)

        self._preview_tbl = _make_kimvi_table(_CONGO_HEADERS)
        self._preview_tbl.setMinimumHeight(200)
        vl.addWidget(self._preview_tbl)
        vl.addWidget(_hsep())

        btn_row = QWidget()
        btn_row.setStyleSheet("background:transparent;")
        bbl = QHBoxLayout(btn_row)
        bbl.setContentsMargins(0, 0, 0, 0)
        bbl.addStretch()

        cancel_btn = _btn("Cancel", primary=False)
        cancel_btn.clicked.connect(self.reject)
        bbl.addWidget(cancel_btn)

        self._import_btn = _btn("Import Sheet", "mdi.check-circle-outline")
        self._import_btn.setEnabled(False)
        self._import_btn.clicked.connect(self._do_import)
        bbl.addWidget(self._import_btn)
        vl.addWidget(btn_row)

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Open Congo Expenses Workbook", "", "Excel (*.xlsx *.xls)"
        )
        if path:
            self._drop.set_path(path)
            self._on_file(path)

    def _on_file(self, path: str) -> None:
        from tahmeed.ui.widgets.upload_busy import UploadBusy

        self._stats_lbl.setText("Reading file…")
        self._source_filename = Path(path).name
        busy = UploadBusy(self, f"Reading {Path(path).name}…", title="Import")
        busy.__enter__()
        try:
            def on_progress(message: str, value: int, maximum: int) -> None:
                busy.update(message, value=value, maximum=maximum)

            sheet_label, records = _parse_congo_last_sheet(path, progress=on_progress)
        except Exception as exc:
            busy.close()
            self._stats_lbl.setText(f"Error reading file: {exc}")
            self._import_btn.setEnabled(False)
            return

        self._sheet_label = sheet_label
        self._records = records
        asyncio.ensure_future(self._check_sheet(sheet_label, records, busy=busy))

    async def _check_sheet(self, sheet_label: str, records: List[dict], busy=None) -> None:
        from tahmeed.services import accountant_service as svc

        try:
            if busy is not None:
                busy.update("Checking if sheet was uploaded…", value=1, maximum=2)
                await busy.tick()
            try:
                exists = await svc.congo_sheet_exists(sheet_label)
            except Exception:
                exists = False

            self._already_exists = exists
            money_in  = sum(r["amount_usd"] for r in records if r["amount_usd"] < 0)
            money_out = sum(r["amount_usd"] for r in records if r["amount_usd"] > 0)
            balance   = money_in + money_out

            if busy is not None:
                busy.update("Building preview…", value=2, maximum=2)
                await busy.tick()

            if exists:
                self._stats_lbl.setText(
                    f"Sheet \"{sheet_label}\" was already uploaded — import blocked."
                )
                self._import_btn.setEnabled(False)
                self._import_btn.setText("Already Uploaded")
            elif not records:
                self._stats_lbl.setText(
                    f"Last sheet \"{sheet_label}\" has no data rows to import."
                )
                self._import_btn.setEnabled(False)
                self._import_btn.setText("Import Sheet")
            else:
                self._stats_lbl.setText(
                    f"Last sheet: {sheet_label}     "
                    f"Rows: {len(records):,}     "
                    f"In: USD {money_in:,.0f}     "
                    f"Out: USD {money_out:,.0f}     "
                    f"Balance: USD {balance:,.0f}"
                )
                self._import_btn.setEnabled(True)
                self._import_btn.setText(f"Import {len(records):,} Rows")

            t = self._preview_tbl
            t.setRowCount(0)
            for rec in records[:10]:
                row = t.rowCount()
                t.insertRow(row)
                _congo_fill_row(t, row, rec)
            _hide_import_upload_chrome(self._drop, self._browse_row)
        finally:
            if busy is not None:
                busy.close()

    def _do_import(self) -> None:
        if self._already_exists or not self._records:
            return
        self._import_btn.setEnabled(False)
        self._import_btn.setText("Importing…")
        asyncio.ensure_future(self._async_import())

    async def _async_import(self) -> None:
        from tahmeed.services import accountant_service as svc
        from tahmeed.ui.accountant.import_truck_gate import run_import_truck_gate
        from tahmeed.ui.async_utils import pause_background_polls
        from tahmeed.ui.widgets.upload_busy import UploadBusy

        docs = []
        for rec in self._records:
            doc = dict(rec)
            doc["sheet_label"]     = self._sheet_label
            doc["upload_id"]       = self._upload_id
            doc["source_filename"] = self._source_filename
            docs.append(doc)

        with pause_background_polls(self):
            try:
                gate = await run_import_truck_gate(
                    self,
                    docs,
                    feed_key="congo_expenses",
                    upload_id=self._upload_id,
                    source_filename=self._source_filename,
                    sheet_label=self._sheet_label,
                    can_add=True,
                )
                if gate.aborted:
                    self._import_btn.setEnabled(True)
                    self._import_btn.setText(f"Import {len(self._records):,} Rows")
                    return
                self._last_skipped = gate.skipped_count
                if not gate.rows:
                    if gate.skipped_count:
                        QMessageBox.information(
                            self,
                            "Import",
                            f"No rows imported. {gate.skipped_count:,} parked in Skipped.",
                        )
                        self.imported.emit(0)
                        self.accept()
                    else:
                        self._import_btn.setEnabled(True)
                        self._import_btn.setText(f"Import {len(self._records):,} Rows")
                    return
                total = len(gate.rows)
                with UploadBusy(
                    self, f"Saving {total:,} rows…", title="Import"
                ) as busy:
                    async def _on_progress(done: int, tot: int) -> None:
                        busy.update(
                            f"Saving {done:,} of {tot:,} rows…",
                            value=done,
                            maximum=max(1, tot),
                        )
                        await busy.tick()

                    busy.update(f"Saving 0 of {total:,} rows…", value=0, maximum=max(1, total))
                    await busy.tick()
                    saved = await svc.save_congo_import(gate.rows, progress=_on_progress)
                self.imported.emit(saved)
                self.accept()
            except Exception as exc:
                QMessageBox.critical(self, "Import Error", str(exc))
                self._import_btn.setEnabled(True)
                self._import_btn.setText(f"Import {len(self._records):,} Rows")


class _CongoExpUploadBrowse(_UploadBrowseChromeMixin, QWidget):
    upload_clicked = Signal(object)
    delete_clicked = Signal(object)
    bulk_delete_clicked = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._uploads: List[dict] = []
        self._build()

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)

        self._park_browse_totals(_TotalsBar([
            ("balance", "Balance USD "),
            ("count",   "Total records: "),
        ], chrome=True))

        self._table = _make_kimvi_table(_CONGO_BROWSE_HEADERS)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.setColumnWidth(1, 160)
        self._table.setColumnWidth(2, 220)
        self._table.setColumnWidth(3, 80)
        self._table.setColumnWidth(4, 80)
        self._table.setColumnWidth(5, 120)
        _bind_feed_columns(self._table, "congo_browse_act")
        self._finish_upload_browse_columns()
        self._table.setCursor(Qt.PointingHandCursor)
        self._table.cellClicked.connect(self._on_browse_cell_clicked)
        self._table.setContextMenuPolicy(Qt.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._on_menu)
        self._add_upload_browse_toolbar(vl)
        vl.addWidget(self._table, 1)

        hint = _lbl(
            "Click a row to open it · use Action or ribbon Delete to trash uploads.",
            size=11, color=_TM,
        )
        hint.setAlignment(Qt.AlignCenter)
        vl.addWidget(hint)

    def refresh(self) -> None:
        asyncio.ensure_future(self._load())

    async def _load(self) -> None:
        from tahmeed.services import accountant_service as svc
        _show_widget_loading(self, "Loading Congo expense uploads…")
        try:
            uploads = await svc.get_congo_uploads()
            self._uploads = uploads
            self._fill(uploads)

        finally:
            _hide_widget_loading(self)

    def _fill(self, uploads: List[dict]) -> None:
        t = self._table
        t.setRowCount(0)
        total_balance = 0.0
        total_recs    = 0

        for up in uploads:
            r = t.rowCount()
            t.insertRow(r)

            import_dt = up.get("import_date")
            date_str = (
                import_dt.strftime("%d %b %Y  %H:%M")
                if isinstance(import_dt, datetime)
                else (str(import_dt) if import_dt else "—")
            )
            count   = int(up.get("record_count", 0))
            balance = float(up.get("balance_usd", 0))

            min_d = up.get("min_expense_date")
            max_d = up.get("max_expense_date")
            if isinstance(min_d, datetime) and isinstance(max_d, datetime):
                date_range = f"{min_d.strftime('%d %b %Y')} — {max_d.strftime('%d %b %Y')}"
            else:
                date_range = "—"

            t.setItem(r, 1, _cell(date_str))
            t.setItem(r, 2, _cell(up.get("source_filename") or "Unknown"))
            t.setItem(r, 3, _cell(up.get("sheet_label") or "—", align=Qt.AlignCenter | Qt.AlignVCenter))
            t.setItem(r, 4, _cell(f"{count:,}", align=Qt.AlignCenter | Qt.AlignVCenter))
            bal_color = _KIMVI_IN_FG if balance < 0 else (_RED if balance > 0 else "")
            t.setItem(r, 5, _cell(
                _kimvi_fmt_amount(balance),
                color=bal_color,
                align=Qt.AlignRight | Qt.AlignVCenter,
            ))
            t.setItem(r, 6, _cell(date_range))
            self._put_upload_row_chrome(r)
            _finish_table_row(t, r)

            total_balance += balance
            total_recs    += count

        self._totals.set_total("balance", total_balance, "Balance USD ")
        self._totals.set_total("count",   total_recs,    "")
        self._sync_bulk_delete_btn()

    def _on_menu(self, pos) -> None:
        row = self._table.rowAt(pos.y())
        if not (0 <= row < len(self._uploads)):
            return
        menu = apply_light_menu(QMenu(self))
        act = menu.addAction("Delete this upload")
        if menu.exec(self._table.viewport().mapToGlobal(pos)) == act:
            self.delete_clicked.emit(self._uploads[row])


class _CongoExpUploadDetail(_UploadDetailChromeMixin, _FeedExportMixin, QWidget):
    _export_title = "Congo Expenses Upload"
    _export_filename = "CongoExpenses_Upload"
    _export_headers = _CONGO_HEADERS
    _export_row_fn = staticmethod(_congo_export_row)
    _export_svc = "get_congo_upload_records"
    _export_kind = "upload"

    back_requested = Signal()
    delete_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._upload_id = ""
        self._upload_doc: dict = {}
        self._search    = ""
        self._loaded    = 0
        self._total     = 0
        self._loading   = False
        self._build()

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)

        self._add_upload_detail_nav(vl)
        self._summary_frame, self._in_lbl, self._out_lbl, self._bal_lbl = (
            self._park_detail_money_kpi("USD")
        )
        self._add_upload_detail_filter_row(
            vl,
            placeholder="Search LPO, truck, description, date…",
            on_search=self._on_search,
        )

        self._table = _make_kimvi_table(_CONGO_HEADERS)
        self._table.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self._sort_state = wire_feed_table_sort(
            self._table, CONGO_SORT,
            default_field="expense_date", default_asc=False,
            on_sort_changed=_feed_sort_reload(self),
        )
        _bind_feed_columns(self._table, "congo")
        vl.addWidget(self._table, 1)

        self._totals = _TotalsBar([("count", "Records: ")])
        vl.addWidget(self._totals)

        self._status_lbl = _lbl("", size=11, color=_TM)
        self._status_lbl.setAlignment(Qt.AlignCenter)
        vl.addWidget(self._status_lbl)

    def load_upload(self, upload_doc: dict) -> None:
        self._upload_doc = upload_doc
        self._upload_id = str(upload_doc.get("_id") or "")
        filename    = upload_doc.get("source_filename") or "Unknown file"
        sheet_label = upload_doc.get("sheet_label") or "—"
        count       = int(upload_doc.get("record_count", 0))
        money_in    = float(upload_doc.get("money_in", 0))
        money_out   = float(upload_doc.get("money_out", 0))
        balance     = float(upload_doc.get("balance_usd", 0))
        import_dt   = upload_doc.get("import_date")
        date_str    = (
            import_dt.strftime("%d %b %Y")
            if isinstance(import_dt, datetime) else ""
        )

        self._crumb_lbl.setText(f"Uploads  ›  {filename}  ›  Sheet {sheet_label}")
        self._info_lbl.setText(
            f"Sheet {sheet_label}   •   {count:,} rows   •   {date_str}"
        )
        _set_congo_summary(self._in_lbl, self._out_lbl, self._bal_lbl, money_in, money_out)
        self._totals.set_total("count", count, "")

        self._search = ""
        self._search_edit.blockSignals(True)
        self._search_edit.setText("")
        self._search_edit.blockSignals(False)
        self._reset_and_load()

    def _reset_and_load(self) -> None:
        self._loaded = 0
        self._total = 0
        self._table.setRowCount(0)
        asyncio.ensure_future(self._load_initial())

    def _update_status(self) -> None:
        if self._loading:
            suffix = "  •  Loading…"
        elif self._loaded >= self._total:
            suffix = ""
        else:
            suffix = "  •  Scroll down for more"
        self._status_lbl.setText(
            f"Showing {self._loaded:,} of {self._total:,}{suffix}"
        )

    async def _load_initial(self) -> None:
        from tahmeed.services import accountant_service as svc
        if not self._upload_id or self._loading:
            return
        self._loading = True
        self._begin_feed_loading()
        self._update_status()
        try:
            try:
                recs, total = await asyncio.gather(
                    svc.get_congo_upload_records(
                        self._upload_id, self._search, _SCROLL_CHUNK, 0,
                        **sort_kw(self._sort_state),
                    ),
                    svc.count_congo_upload_records(self._upload_id, self._search),
                )
            except Exception:
                self._status_lbl.setText("Failed to load records.")
                return
            self._total = total
            self._append_rows(recs)
            self._loaded = len(recs)
            self._totals.set_total("count", total, "")
            self._update_status()

        finally:
            self._loading = False
            self._end_feed_loading()

    async def _load_more(self) -> None:
        from tahmeed.services import accountant_service as svc
        if not self._upload_id or self._loading or self._loaded >= self._total:
            return
        self._loading = True
        self._update_status()
        try:
            recs = await svc.get_congo_upload_records(
                self._upload_id, self._search, _SCROLL_CHUNK, self._loaded,
                **sort_kw(self._sort_state),
            )
        except Exception:
            self._loading = False
            self._update_status()
            return
        if recs:
            self._append_rows(recs)
            self._loaded += len(recs)
        self._totals.set_total("count", self._total, "")
        self._loading = False
        self._update_status()

    def _append_rows(self, recs: List[dict]) -> None:
        for rec in recs:
            r = self._table.rowCount()
            self._table.insertRow(r)
            _congo_fill_row(self._table, r, rec)

    def _on_scroll(self, value: int) -> None:
        bar = self._table.verticalScrollBar()
        if bar.maximum() <= 0:
            return
        if value >= bar.maximum() - 24:
            asyncio.ensure_future(self._load_more())

    def _on_search(self, text: str) -> None:
        self._search = text
        self._reset_and_load()


class CongoExpensesWidget(_FeedRibbonPageMixin, QWidget):
    """Congo Expenses: title + QB-style ribbon + filters left / tabs right."""

    _ribbon_uploads_tab = 3
    _ribbon_filter_tab_indexes = {0, 1, 2}

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # Dashboard shows this shell first, then schedule_call(refresh) so the
        # tab switch is instant — do not load data inside __init__.
        self._build()

    def _build(self) -> None:
        from tahmeed.ui.widgets.feed_ribbon_toolbar import FeedRibbonToolbar

        self.setStyleSheet(f"background:{_BG};")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(16, 12, 16, 12)
        vl.setSpacing(8)

        vl.addWidget(_PageHeader("Congo Expenses", "mdi.map-marker"))

        self._ribbon = FeedRibbonToolbar(
            import_label="Import Latest\nSheet",
            import_tip="Import the latest sheet from a Congo Expenses workbook",
            bulk_import_label="Bulk Import\nAll Sheets",
        )
        self._wire_feed_ribbon()
        vl.addWidget(self._ribbon)

        self._tabs = _SegmentTabBar(
            ["All Entries", "Money In", "Called Out", "Uploads", "Skipped"],
            stretch=False,
        )
        chrome, self._chrome_filters = _make_feed_chrome_bar(self._tabs)
        vl.addWidget(chrome)

        self._main_stack = QStackedWidget()
        self._main_stack.setStyleSheet("background:transparent;")

        self._all_entries = _CongoAllEntries()
        self._main_stack.addWidget(self._all_entries)

        self._money_in = _CongoMoneyInEntries()
        self._main_stack.addWidget(self._money_in)

        self._called_out = _CongoCalledOutEntries()
        self._main_stack.addWidget(self._called_out)

        upload_host = QWidget()
        upload_host.setStyleSheet("background:transparent;")
        upload_vl = QVBoxLayout(upload_host)
        upload_vl.setContentsMargins(0, 0, 0, 0)
        upload_vl.setSpacing(0)

        self._upload_stack = QStackedWidget()
        self._upload_stack.setStyleSheet("background:transparent;")

        self._browse = _CongoExpUploadBrowse()
        self._browse.upload_clicked.connect(self._show_detail)
        self._browse.delete_clicked.connect(self._on_delete_upload)
        self._browse.bulk_delete_clicked.connect(self._on_bulk_delete_uploads)
        self._upload_stack.addWidget(self._browse)

        self._detail = _CongoExpUploadDetail()
        self._detail.back_requested.connect(self._show_browse)
        self._detail.delete_requested.connect(self._on_delete_upload)
        self._upload_stack.addWidget(self._detail)

        upload_vl.addWidget(self._upload_stack, 1)
        self._main_stack.addWidget(upload_host)

        from tahmeed.ui.accountant.skipped_trucks_tab import SkippedTrucksTab
        self._skipped = SkippedTrucksTab("congo_expenses")
        _bind_skipped_segment_badge(
            self._tabs, 4, self._skipped, feed_key="congo_expenses"
        )
        self._main_stack.addWidget(self._skipped)

        self._tabs.tab_changed.connect(self._on_main_tab)
        vl.addWidget(self._main_stack, 1)
        self._sync_chrome_for_tab(0)

    def _on_main_tab(self, idx: int) -> None:
        self._main_stack.setCurrentIndex(idx)
        self._sync_chrome_for_tab(idx)
        if idx == 1:
            self._money_in.refresh()
        elif idx == 2:
            self._called_out.refresh()
        elif idx == 3:
            self._show_browse()
        elif idx == 4:
            self._skipped.refresh()

    def refresh(self) -> None:
        # Default pane only — other tabs refresh on first visit via _on_main_tab.
        self._all_entries.refresh()

    def _show_browse(self) -> None:
        self._upload_stack.setCurrentIndex(0)
        self._browse.refresh()
        self._sync_upload_chrome()

    def _show_detail(self, upload_doc: dict) -> None:
        self._tabs.set_index(3, emit=False)
        self._main_stack.setCurrentIndex(3)
        self._upload_stack.setCurrentIndex(1)
        self._detail.load_upload(upload_doc)
        self._sync_upload_chrome()

    def _download_template(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Import Template",
            "Congo_Expenses_Import_Template.xlsx",
            "Excel Files (*.xlsx)",
        )
        if not path:
            return
        try:
            _write_xlsx_template(path, "", _CONGO_HEADERS)
            QMessageBox.information(
                self, "Template Saved",
                f"Empty template saved to:\n{path}\n\n"
                "Fill in your data using the column headers shown, then import the file.",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Template Error", str(exc))

    def _open_import(self) -> None:
        from tahmeed.services import accountant_service as svc
        dlg = BulkSheetImportDialog(
            title="Import Sheets — Congo Expenses",
            hint=(
                "Choose which sheets to import. "
                "The last sheet is pre-selected — use Select All New, Select Last, "
                "or tick individual sheets. Already uploaded sheets stay blocked."
            ),
            parse_all_fn=_parse_congo_all_sheets,
            existing_fn=svc.congo_existing_sheet_labels,
            save_fn=svc.save_congo_import,
            feed_key="congo_expenses",
            initial_selection="last",
            parent=self,
        )
        dlg.imported.connect(self._on_bulk_imported)
        dlg.exec()

    def _on_imported(self, n: int) -> None:
        skipped = int(getattr(self.sender(), "_last_skipped", 0) or 0)
        msg = f"Imported {n:,} rows."
        if skipped:
            msg += f"\n{skipped:,} parked in Skipped for follow-up."
        QMessageBox.information(self, "Import Complete", msg)
        self._all_entries.refresh()
        self._money_in.refresh()
        self._called_out.refresh()
        self._show_browse()
        if skipped:
            self._tabs.set_index(4)
            self._skipped.refresh()
        else:
            self._tabs.set_index(3)

    def _open_bulk_import(self) -> None:
        from tahmeed.services import accountant_service as svc
        dlg = BulkSheetImportDialog(
            title="Bulk Import — Congo Expenses",
            hint=(
                "Every sheet in the workbook is listed. "
                "All new sheets are pre-selected — adjust with Select All New, "
                "Select Last, Clear, or individual checkboxes. "
                "Already uploaded sheets are skipped."
            ),
            parse_all_fn=_parse_congo_all_sheets,
            existing_fn=svc.congo_existing_sheet_labels,
            save_fn=svc.save_congo_import,
            feed_key="congo_expenses",
            initial_selection="all",
            parent=self,
        )
        dlg.imported.connect(self._on_bulk_imported)
        dlg.exec()

    def _on_bulk_imported(self, sheets: int, rows: int) -> None:
        skipped = int(getattr(self.sender(), "_last_skipped", 0) or 0)
        msg = (
            f"Imported {sheets:,} sheet{'s' if sheets != 1 else ''} ({rows:,} rows)."
        )
        if skipped:
            msg += f"\n{skipped:,} parked in Skipped for follow-up."
        QMessageBox.information(self, "Bulk Import Complete", msg)
        self._all_entries.refresh()
        self._money_in.refresh()
        self._called_out.refresh()
        self._show_browse()
        if skipped:
            self._tabs.set_index(4)
            self._skipped.refresh()
        else:
            self._tabs.set_index(3)

    def _on_delete_upload(self, upload_doc: dict) -> None:
        upload_id = str(upload_doc.get("_id") or "")
        if not upload_id:
            return
        filename = str(upload_doc.get("source_filename") or "Unknown file")
        sheet_label = upload_doc.get("sheet_label") or "—"
        count = int(upload_doc.get("record_count", 0))
        from tahmeed.ui.accountant.feed_upload_actions import confirm_move_upload_to_trash
        label = f'{filename} / {sheet_label}'
        if not confirm_move_upload_to_trash(self, filename=label, count=count):
            return
        from tahmeed.ui.async_utils import schedule_coro
        schedule_coro(self._delete_upload(upload_id, label))

    async def _delete_upload(self, upload_id: str, filename: str = "") -> None:
        from tahmeed.ui.accountant.feed_upload_actions import soft_delete_upload_with_undo

        def _done() -> None:
            self._all_entries.refresh()
            self._money_in.refresh()
            self._called_out.refresh()
            self._show_browse()

        await soft_delete_upload_with_undo(
            self,
            feed_slug="congo",
            upload_id=upload_id,
            filename=filename,
            on_done=_done,
        )


    def _on_bulk_delete_uploads(self, docs: list) -> None:
        def _done() -> None:
            self._all_entries.refresh()
            self._money_in.refresh()
            self._called_out.refresh()
            self._show_browse()

        _start_bulk_upload_delete(
            self,
            docs,
            feed_slug="congo",
            on_done=_done,
        )

# ═══════════════════════════════════════════════════════════════════════════════
#  4. AhmedKimviWidget  — Excel import (last sheet), upload browse + detail
# ═══════════════════════════════════════════════════════════════════════════════

_KIMVI_HEADERS = ["S/NO", "DATE", "TRUCK NO", "PARTICULARS", "AMOUNT (USD)"]

_KIMVI_BROWSE_HEADERS = upload_browse_headers([
    "UPLOAD DATE", "FILE NAME", "SHEET", "RECORDS", "BALANCE (USD)", "DATE RANGE",
])

_KIMVI_IN_FG = _CREDIT_FG
_make_kimvi_table = _make_table


def _parse_kimvi_sheet(ws) -> List[dict]:
    """Parse one Ahmed Kimvi worksheet into row dicts."""
    rows = list(ws.iter_rows(values_only=True))
    if len(rows) < 2:
        return []

    records: List[dict] = []
    for row_idx, row in enumerate(rows[1:], start=2):
        if not any(c is not None for c in row):
            continue

        s_no        = row[0] if len(row) > 0 else None
        dt          = row[1] if len(row) > 1 else None
        truck       = row[2] if len(row) > 2 else None
        particulars = row[3] if len(row) > 3 else None
        amount      = row[4] if len(row) > 4 else None

        particulars_str = str(particulars).strip() if particulars is not None else ""
        if particulars_str.upper() == "TOTAL":
            continue

        try:
            amt = float(amount) if amount is not None else 0.0
        except (TypeError, ValueError):
            amt = 0.0

        expense_date = parse_excel_date(dt)
        date_str = (
            format_excel_date(expense_date, "%d %b %Y")
            if expense_date is not None
            else (str(dt).strip() if dt is not None else "")
        )

        truck_str = str(truck).strip() if truck is not None else ""

        serial_no: Optional[int] = None
        if s_no is not None and str(s_no).strip():
            try:
                serial_no = int(float(s_no))
            except (TypeError, ValueError):
                serial_no = None

        records.append({
            "serial_no":    serial_no,
            "date_str":     date_str,
            "expense_date": expense_date,
            "truck_no":     truck_str,
            "description":  particulars_str,
            "amount_usd":   amt,
            "is_advance":   serial_no is None,
            "row_index":    row_idx,
        })

    return records


def _parse_kimvi_last_sheet(
    path: str,
    progress: Optional[Callable[[str, int, int], None]] = None,
) -> Tuple[str, List[dict]]:
    """Read only the last worksheet from an Ahmed Kimvi expenses workbook."""
    if not _HAS_OPENPYXL:
        raise RuntimeError("openpyxl is required to import Ahmed Kimvi Excel files.")

    _report_parse_progress(progress, "Opening workbook…", 0, 2)
    wb = openpyxl.load_workbook(path, data_only=True)
    if not wb.sheetnames:
        _report_parse_progress(progress, "No sheets found", 2, 2)
        return "", []

    sheet_name = wb.sheetnames[-1]
    _report_parse_progress(progress, f"Parsing sheet: {sheet_name}", 1, 2)
    records = _parse_kimvi_sheet(wb[sheet_name])
    _report_parse_progress(
        progress,
        f"Read {len(records):,} rows from {sheet_name}",
        2,
        2,
    )
    return sheet_name, records


def _parse_kimvi_all_sheets(
    path: str,
    progress: Optional[Callable[[str, int, int], None]] = None,
) -> List[dict]:
    """Parse every worksheet in an Ahmed Kimvi expenses workbook."""
    if not _HAS_OPENPYXL:
        raise RuntimeError("openpyxl is required to import Ahmed Kimvi Excel files.")

    _report_parse_progress(progress, "Opening workbook…", 0, 1)
    wb = openpyxl.load_workbook(path, data_only=True)
    names = list(wb.sheetnames)
    n = max(1, len(names))
    _report_parse_progress(progress, f"Loaded {len(names):,} sheet(s)…", 0, n)
    batches: List[dict] = []
    for i, sheet_name in enumerate(names):
        records = _parse_kimvi_sheet(wb[sheet_name])
        if records:
            batches.append({"sheet_label": sheet_name, "records": records})
        _report_parse_progress(
            progress,
            f"Parsing sheet {i + 1:,} of {len(names):,}: {sheet_name}",
            i + 1,
            n,
        )
    return batches


_BULK_SHEET_HEADERS = ["SHEET", "RECORDS", "BALANCE (USD)", "STATUS"]


class BulkSheetImportDialog(QDialog):
    """Import selected worksheets from a multi-sheet expenses workbook.

    Users can pick last sheet, all new sheets, or any custom subset via checkboxes.
    Already-uploaded sheet names stay unchecked and cannot be selected.
    """

    imported = Signal(int, int)   # (sheets_imported, total_rows)

    def __init__(
        self,
        title: str,
        hint: str,
        parse_all_fn,
        existing_fn,
        save_fn,
        balance_fn=None,
        balance_header: str = "BALANCE (USD)",
        feed_key: str = "",
        initial_selection: str = "all",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._title          = title
        self._parse_all_fn   = parse_all_fn
        self._existing_fn    = existing_fn
        self._save_fn        = save_fn
        self._balance_fn     = balance_fn or (
            lambda records: sum(r.get("amount_usd", 0) for r in records)
        )
        self._balance_header = balance_header
        self._feed_key       = feed_key
        # "all" = pre-check every new sheet; "last" = pre-check last sheet only
        self._initial_selection = (
            "last" if str(initial_selection).lower() == "last" else "all"
        )
        self._source_filename = ""
        self._sheet_rows: List[dict] = []   # all sheets + status + records
        self._checkboxes: List[QCheckBox] = []
        self._skipped_count = 0
        self._last_skipped = 0

        self.setWindowTitle(title)
        self.setMinimumWidth(760)
        self.setMinimumHeight(520)
        self.setStyleSheet(f"background:{_WHITE};")
        self._build()
        self._hint_lbl.setText(hint)

    def _build(self) -> None:
        vl = QVBoxLayout(self)
        vl.setSpacing(12)
        vl.setContentsMargins(20, 20, 20, 20)

        self._hint_lbl = _lbl("", size=12, color=_T2)
        vl.addWidget(self._hint_lbl)

        self._drop = _DropZone()
        self._drop.file_dropped.connect(self._on_file)
        vl.addWidget(self._drop)

        self._browse_row = QWidget()
        self._browse_row.setStyleSheet("background:transparent;")
        brl = QHBoxLayout(self._browse_row)
        brl.setContentsMargins(0, 0, 0, 0)
        browse_btn = _btn("Browse File", "mdi.folder-open-outline", primary=False)
        browse_btn.clicked.connect(self._browse)
        brl.addStretch()
        brl.addWidget(browse_btn)
        vl.addWidget(self._browse_row)

        self._stats_lbl = _lbl("No file loaded.", size=12, color=_T2)
        vl.addWidget(self._stats_lbl)
        vl.addWidget(_hsep())

        title_row = QWidget()
        title_row.setStyleSheet("background:transparent;")
        trl = QHBoxLayout(title_row)
        trl.setContentsMargins(0, 0, 0, 0)
        trl.setSpacing(8)
        trl.addWidget(_lbl("Sheets in workbook", size=12, weight=600))
        trl.addStretch()

        self._sel_all_btn = _btn("Select All New", primary=False, height=28)
        self._sel_all_btn.setEnabled(False)
        self._sel_all_btn.clicked.connect(self._select_all_new)
        trl.addWidget(self._sel_all_btn)

        self._sel_last_btn = _btn("Select Last", primary=False, height=28)
        self._sel_last_btn.setEnabled(False)
        self._sel_last_btn.clicked.connect(self._select_last)
        trl.addWidget(self._sel_last_btn)

        self._sel_clear_btn = _btn("Clear", primary=False, height=28)
        self._sel_clear_btn.setEnabled(False)
        self._sel_clear_btn.clicked.connect(self._clear_selection)
        trl.addWidget(self._sel_clear_btn)
        vl.addWidget(title_row)

        bulk_headers = ["", "SHEET", "RECORDS", self._balance_header, "STATUS"]
        self._preview_tbl = _make_kimvi_table(bulk_headers)
        self._preview_tbl.setMinimumHeight(260)
        self._preview_tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
        self._preview_tbl.setColumnWidth(0, 36)
        vl.addWidget(self._preview_tbl, 1)
        vl.addWidget(_hsep())

        btn_row = QWidget()
        btn_row.setStyleSheet("background:transparent;")
        bbl = QHBoxLayout(btn_row)
        bbl.setContentsMargins(0, 0, 0, 0)
        bbl.addStretch()

        cancel_btn = _btn("Cancel", primary=False)
        cancel_btn.clicked.connect(self.reject)
        bbl.addWidget(cancel_btn)

        self._import_btn = _btn("Import Selected Sheets", "mdi.check-all")
        self._import_btn.setEnabled(False)
        self._import_btn.clicked.connect(self._do_import)
        bbl.addWidget(self._import_btn)
        vl.addWidget(btn_row)

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, self._title, "", "Excel (*.xlsx *.xls)"
        )
        if path:
            self._drop.set_path(path)
            self._on_file(path)

    def _on_file(self, path: str) -> None:
        from tahmeed.ui.widgets.upload_busy import UploadBusy

        self._stats_lbl.setText("Reading file…")
        self._source_filename = Path(path).name
        busy = UploadBusy(self, f"Reading {Path(path).name}…", title="Import")
        busy.__enter__()
        try:
            def on_progress(message: str, value: int, maximum: int) -> None:
                busy.update(message, value=value, maximum=maximum)

            batches = self._parse_all_fn(path, progress=on_progress)
        except Exception as exc:
            busy.close()
            self._stats_lbl.setText(f"Error reading file: {exc}")
            self._import_btn.setEnabled(False)
            self._sheet_rows = []
            self._checkboxes = []
            self._preview_tbl.setRowCount(0)
            self._set_select_btns_enabled(False)
            return

        # Keep the same busy dialog through sheet-status checks (no empty gap).
        asyncio.ensure_future(self._check_batches(batches, busy=busy))

    async def _check_batches(self, batches: List[dict], busy=None) -> None:
        try:
            n = max(1, len(batches))
            if busy is not None:
                busy.update("Checking uploaded sheets…", value=0, maximum=n)
                await busy.tick()

            labels = [b["sheet_label"] for b in batches]
            try:
                existing: set = await self._existing_fn(labels)
            except Exception:
                existing = set()

            self._sheet_rows = []
            self._skipped_count = 0

            for i, batch in enumerate(batches):
                label   = batch["sheet_label"]
                records = list(batch["records"])
                balance = self._balance_fn(records)
                status = "New"
                if busy is not None:
                    busy.update(
                        f"Checking sheet {i + 1:,} of {len(batches):,}: {label}",
                        value=i + 1,
                        maximum=n,
                    )
                    await busy.tick()
                if self._feed_key == "zambia_parking" and records:
                    # Exact whole-statement content only (not ticket / sheet-name).
                    from tahmeed.services import accountant_service as svc
                    try:
                        matching = await svc.zambia_exact_content_already_uploaded(records)
                    except Exception:
                        matching = []
                    if matching:
                        status = "Already uploaded"
                        self._skipped_count += 1
                elif label in existing:
                    status = "Already uploaded"
                    self._skipped_count += 1

                self._sheet_rows.append({
                    "sheet_label": label,
                    "records":     records,
                    "upload_id":   str(uuid.uuid4()),
                    "count":       len(records),
                    "balance":     balance,
                    "status":      status,
                })

            if busy is not None:
                busy.update("Building preview…", value=n, maximum=n)
                await busy.tick()

            new_sheets = sum(1 for r in self._sheet_rows if r["status"] == "New")
            new_rows   = sum(
                r["count"] for r in self._sheet_rows if r["status"] == "New"
            )

            if not batches:
                self._stats_lbl.setText("Workbook has no sheets with data to import.")
            elif new_sheets == 0:
                self._stats_lbl.setText(
                    f"All {len(batches):,} sheets were already uploaded — nothing new to import."
                )
            else:
                self._stats_lbl.setText(
                    f"Sheets ready: {new_sheets:,} / {len(batches):,}     "
                    f"New rows: {new_rows:,}     "
                    f"Already uploaded sheets: {self._skipped_count:,}"
                )

            self._fill_preview()
            _hide_import_upload_chrome(self._drop, self._browse_row)
            self._apply_initial_selection()
            self._set_select_btns_enabled(bool(self._sheet_rows))
            self._refresh_import_btn()
        finally:
            if busy is not None:
                busy.close()

    def _fill_preview(self) -> None:
        t = self._preview_tbl
        t.setRowCount(0)
        self._checkboxes = []

        for i, row in enumerate(self._sheet_rows):
            r = t.rowCount()
            t.insertRow(r)
            status = row["status"]
            is_new = status == "New"
            status_color = _GREEN if is_new else _TM

            cb = QCheckBox()
            cb.setEnabled(is_new)
            cb.setStyleSheet("background:transparent;margin-left:8px;")
            cb.stateChanged.connect(self._refresh_import_btn)
            self._checkboxes.append(cb)
            wrap = QWidget()
            wrap.setStyleSheet("background:transparent;")
            wl = QHBoxLayout(wrap)
            wl.setContentsMargins(0, 0, 0, 0)
            wl.setAlignment(Qt.AlignCenter)
            wl.addWidget(cb)
            t.setCellWidget(r, 0, wrap)

            t.setItem(r, 1, _cell(row["sheet_label"]))
            t.setItem(r, 2, _cell(
                f"{row['count']:,}", align=Qt.AlignCenter | Qt.AlignVCenter,
            ))
            balance = row["balance"]
            bal_color = _KIMVI_IN_FG if balance < 0 else (_RED if balance > 0 else "")
            t.setItem(r, 3, _cell(
                _kimvi_fmt_amount(balance),
                mono=True,
                color=bal_color,
                align=Qt.AlignRight | Qt.AlignVCenter,
            ))
            t.setItem(r, 4, _cell(status, color=status_color))
            _finish_table_row(t, r, _stripe_bg(i))

    def _set_select_btns_enabled(self, enabled: bool) -> None:
        self._sel_all_btn.setEnabled(enabled)
        self._sel_last_btn.setEnabled(enabled)
        self._sel_clear_btn.setEnabled(enabled)

    def _apply_initial_selection(self) -> None:
        if self._initial_selection == "last":
            self._select_last()
        else:
            self._select_all_new()

    def _select_all_new(self) -> None:
        for i, row in enumerate(self._sheet_rows):
            if i < len(self._checkboxes) and row["status"] == "New":
                self._checkboxes[i].setChecked(True)
        self._refresh_import_btn()

    def _select_last(self) -> None:
        for cb in self._checkboxes:
            cb.setChecked(False)
        if not self._sheet_rows:
            self._refresh_import_btn()
            return
        last_i = len(self._sheet_rows) - 1
        if self._sheet_rows[last_i]["status"] == "New":
            self._checkboxes[last_i].setChecked(True)
        self._refresh_import_btn()

    def _clear_selection(self) -> None:
        for cb in self._checkboxes:
            cb.setChecked(False)
        self._refresh_import_btn()

    def _selected_batches(self) -> List[dict]:
        selected: List[dict] = []
        for i, row in enumerate(self._sheet_rows):
            if (
                i < len(self._checkboxes)
                and self._checkboxes[i].isChecked()
                and row["status"] == "New"
            ):
                selected.append(row)
        return selected

    def _refresh_import_btn(self) -> None:
        selected = self._selected_batches()
        if not selected:
            self._import_btn.setEnabled(False)
            if self._sheet_rows and all(
                r["status"] != "New" for r in self._sheet_rows
            ):
                self._import_btn.setText("Nothing to Import")
            else:
                self._import_btn.setText("Import Selected Sheets")
            return
        n = len(selected)
        rows = sum(len(b["records"]) for b in selected)
        self._import_btn.setEnabled(True)
        self._import_btn.setText(
            f"Import {n:,} Sheet{'s' if n != 1 else ''} ({rows:,} rows)"
        )

    def _do_import(self) -> None:
        pending = self._selected_batches()
        if not pending:
            return
        self._import_btn.setEnabled(False)
        self._import_btn.setText("Importing…")
        asyncio.ensure_future(self._async_import(pending))

    async def _async_import(self, pending: List[dict]) -> None:
        from tahmeed.ui.accountant.import_truck_gate import run_bulk_import_truck_gate
        from tahmeed.services.import_truck_check import truck_field_for
        from tahmeed.ui.async_utils import pause_background_polls
        from tahmeed.ui.widgets.upload_busy import UploadBusy

        sheets_imported = 0
        total_rows      = 0
        total_skipped   = 0

        with pause_background_polls(self):
            try:
                prepared: List[dict] = []
                for batch in pending:
                    docs = []
                    for rec in batch["records"]:
                        doc = dict(rec)
                        doc["sheet_label"]     = batch["sheet_label"]
                        doc["upload_id"]       = batch["upload_id"]
                        doc["source_filename"] = self._source_filename
                        docs.append(doc)
                    prepared.append({
                        **batch,
                        "docs": docs,
                    })

                if self._feed_key and truck_field_for(self._feed_key):
                    gate = await run_bulk_import_truck_gate(
                        self,
                        prepared,
                        feed_key=self._feed_key,
                        source_filename=self._source_filename,
                        can_add=True,
                    )
                    if gate.aborted:
                        self._refresh_import_btn()
                        return
                    prepared = gate.batches
                    total_skipped = gate.skipped_count

                total_docs = sum(len(b.get("docs") or []) for b in prepared)
                rows_done = 0
                with UploadBusy(
                    self,
                    f"Saving {total_docs:,} rows…",
                    title="Import",
                ) as busy:
                    busy.update(
                        f"Saving 0 of {total_docs:,} rows…",
                        value=0,
                        maximum=max(1, total_docs),
                    )
                    await busy.tick()

                    for bi, batch in enumerate(prepared):
                        docs = list(batch.get("docs") or [])
                        if not docs:
                            continue

                        if self._feed_key == "zambia_parking" and batch.get("records"):
                            from tahmeed.services import accountant_service as svc
                            file_hash = svc.zambia_batch_content_hash(batch["records"])
                            for row in docs:
                                row["content_hash"] = file_hash

                        label = str(batch.get("sheet_label") or f"Sheet {bi + 1}")
                        base_done = rows_done

                        async def _on_save_progress(
                            done: int,
                            _total: int,
                            *,
                            _base: int = base_done,
                            _label: str = label,
                        ) -> None:
                            overall = min(_base + done, total_docs)
                            busy.update(
                                f"Saving {_label} · {overall:,} of {total_docs:,} rows…",
                                value=overall,
                                maximum=max(1, total_docs),
                            )
                            await busy.tick()

                        saved = await self._save_fn(docs, progress=_on_save_progress)
                        rows_done += len(docs)
                        if saved:
                            sheets_imported += 1
                            total_rows      += saved

                    busy.update(
                        f"Saved {total_rows:,} of {total_docs:,} rows",
                        value=max(1, total_docs),
                        maximum=max(1, total_docs),
                    )
                    await busy.tick()

                self._last_skipped = total_skipped
                if sheets_imported or total_skipped:
                    self.imported.emit(sheets_imported, total_rows)
                    self.accept()
                else:
                    self._refresh_import_btn()
            except Exception as exc:
                QMessageBox.critical(self, "Bulk Import Error", str(exc))
            self._refresh_import_btn()


class KimviImportDialog(QDialog):
    """Import the last worksheet from an Ahmed Kimvi expenses workbook."""

    imported = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._upload_id       = str(uuid.uuid4())
        self._source_filename = ""
        self._sheet_label     = ""
        self._records: List[dict] = []
        self._already_exists  = False

        self.setWindowTitle("Import — Ahmed Kimvi (Klesa)")
        self.setMinimumWidth(680)
        self.setStyleSheet(f"background:{_WHITE};")
        self._build()

    def _build(self) -> None:
        vl = QVBoxLayout(self)
        vl.setSpacing(12)
        vl.setContentsMargins(20, 20, 20, 20)

        hint = _lbl(
            "Only the last sheet in the workbook will be imported "
            "(one visit period per upload).",
            size=12, color=_T2,
        )
        vl.addWidget(hint)

        self._drop = _DropZone()
        self._drop.file_dropped.connect(self._on_file)
        vl.addWidget(self._drop)

        self._browse_row = QWidget()
        self._browse_row.setStyleSheet("background:transparent;")
        brl = QHBoxLayout(self._browse_row)
        brl.setContentsMargins(0, 0, 0, 0)
        browse_btn = _btn("Browse File", "mdi.folder-open-outline", primary=False)
        browse_btn.clicked.connect(self._browse)
        brl.addStretch()
        brl.addWidget(browse_btn)
        vl.addWidget(self._browse_row)

        self._stats_lbl = _lbl("No file loaded.", size=12, color=_T2)
        vl.addWidget(self._stats_lbl)

        vl.addWidget(_hsep())

        preview_title = _lbl("Preview (first 10 rows)", size=12, weight=600)
        vl.addWidget(preview_title)

        self._preview_tbl = _make_kimvi_table(_KIMVI_HEADERS)
        self._preview_tbl.setMinimumHeight(200)
        vl.addWidget(self._preview_tbl)

        vl.addWidget(_hsep())

        btn_row = QWidget()
        btn_row.setStyleSheet("background:transparent;")
        bbl = QHBoxLayout(btn_row)
        bbl.setContentsMargins(0, 0, 0, 0)
        bbl.addStretch()

        cancel_btn = _btn("Cancel", primary=False)
        cancel_btn.clicked.connect(self.reject)
        bbl.addWidget(cancel_btn)

        self._import_btn = _btn("Import Sheet", "mdi.check-circle-outline")
        self._import_btn.setEnabled(False)
        self._import_btn.clicked.connect(self._do_import)
        bbl.addWidget(self._import_btn)

        vl.addWidget(btn_row)

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Open Ahmed Kimvi Workbook", "", "Excel (*.xlsx *.xls)"
        )
        if path:
            self._drop.set_path(path)
            self._on_file(path)

    def _on_file(self, path: str) -> None:
        from tahmeed.ui.widgets.upload_busy import UploadBusy

        self._stats_lbl.setText("Reading file…")
        self._source_filename = Path(path).name
        busy = UploadBusy(self, f"Reading {Path(path).name}…", title="Import")
        busy.__enter__()
        try:
            def on_progress(message: str, value: int, maximum: int) -> None:
                busy.update(message, value=value, maximum=maximum)

            sheet_label, records = _parse_kimvi_last_sheet(path, progress=on_progress)
        except Exception as exc:
            busy.close()
            self._stats_lbl.setText(f"Error reading file: {exc}")
            self._import_btn.setEnabled(False)
            return

        self._sheet_label = sheet_label
        self._records = records
        asyncio.ensure_future(self._check_sheet(sheet_label, records, busy=busy))

    async def _check_sheet(self, sheet_label: str, records: List[dict], busy=None) -> None:
        from tahmeed.services import accountant_service as svc

        try:
            if busy is not None:
                busy.update("Checking if sheet was uploaded…", value=1, maximum=2)
                await busy.tick()
            try:
                exists = await svc.kimvi_sheet_exists(sheet_label)
            except Exception:
                exists = False

            self._already_exists = exists
            money_in  = sum(r["amount_usd"] for r in records if r["amount_usd"] < 0)
            money_out = sum(r["amount_usd"] for r in records if r["amount_usd"] > 0)
            balance   = money_in + money_out

            if busy is not None:
                busy.update("Building preview…", value=2, maximum=2)
                await busy.tick()

            if exists:
                self._stats_lbl.setText(
                    f"Sheet \"{sheet_label}\" was already uploaded — import blocked."
                )
                self._import_btn.setEnabled(False)
                self._import_btn.setText("Already Uploaded")
            elif not records:
                self._stats_lbl.setText(
                    f"Last sheet \"{sheet_label}\" has no data rows to import."
                )
                self._import_btn.setEnabled(False)
                self._import_btn.setText("Import Sheet")
            else:
                self._stats_lbl.setText(
                    f"Last sheet: {sheet_label}     "
                    f"Rows: {len(records):,}     "
                    f"In: USD {money_in:,.0f}     "
                    f"Out: USD {money_out:,.0f}     "
                    f"Balance: USD {balance:,.0f}"
                )
                self._import_btn.setEnabled(True)
                self._import_btn.setText(f"Import {len(records):,} Rows")

            self._fill_preview(records[:10])
            _hide_import_upload_chrome(self._drop, self._browse_row)
        finally:
            if busy is not None:
                busy.close()

    def _fill_preview(self, rows: List[dict]) -> None:
        t = self._preview_tbl
        t.setRowCount(0)
        for rec in rows:
            r = t.rowCount()
            t.insertRow(r)
            _kimvi_fill_row(t, r, rec)

    def _do_import(self) -> None:
        if self._already_exists or not self._records:
            return
        self._import_btn.setEnabled(False)
        self._import_btn.setText("Importing…")
        asyncio.ensure_future(self._async_import())

    async def _async_import(self) -> None:
        from tahmeed.services import accountant_service as svc
        from tahmeed.ui.accountant.import_truck_gate import run_import_truck_gate
        from tahmeed.ui.async_utils import pause_background_polls
        from tahmeed.ui.widgets.upload_busy import UploadBusy

        docs = []
        for rec in self._records:
            doc = dict(rec)
            doc["sheet_label"]     = self._sheet_label
            doc["upload_id"]       = self._upload_id
            doc["source_filename"] = self._source_filename
            docs.append(doc)

        with pause_background_polls(self):
            try:
                gate = await run_import_truck_gate(
                    self,
                    docs,
                    feed_key="ahmed_kimvi",
                    upload_id=self._upload_id,
                    source_filename=self._source_filename,
                    sheet_label=self._sheet_label,
                    can_add=True,
                )
                if gate.aborted:
                    self._import_btn.setEnabled(True)
                    self._import_btn.setText(f"Import {len(self._records):,} Rows")
                    return
                self._last_skipped = gate.skipped_count
                if not gate.rows:
                    if gate.skipped_count:
                        QMessageBox.information(
                            self,
                            "Import",
                            f"No rows imported. {gate.skipped_count:,} parked in Skipped.",
                        )
                        self.imported.emit(0)
                        self.accept()
                    else:
                        self._import_btn.setEnabled(True)
                        self._import_btn.setText(f"Import {len(self._records):,} Rows")
                    return
                total = len(gate.rows)
                with UploadBusy(
                    self, f"Saving {total:,} rows…", title="Import"
                ) as busy:
                    async def _on_progress(done: int, tot: int) -> None:
                        busy.update(
                            f"Saving {done:,} of {tot:,} rows…",
                            value=done,
                            maximum=max(1, tot),
                        )
                        await busy.tick()

                    busy.update(f"Saving 0 of {total:,} rows…", value=0, maximum=max(1, total))
                    await busy.tick()
                    saved = await svc.save_kimvi_import(gate.rows, progress=_on_progress)
                self.imported.emit(saved)
                self.accept()
            except Exception as exc:
                QMessageBox.critical(self, "Import Error", str(exc))
                self._import_btn.setEnabled(True)
                self._import_btn.setText(f"Import {len(self._records):,} Rows")


def _kimvi_fill_row(t: QTableWidget, r: int, rec: dict) -> None:
    """Populate one Ahmed Kimvi row — green tint for money-in, slate stripe otherwise."""
    serial = rec.get("serial_no")
    amt    = rec.get("amount_usd", 0)
    try:
        amt_f = float(amt) if amt is not None else 0.0
    except (TypeError, ValueError):
        amt_f = 0.0

    is_in   = amt_f < 0
    row_bg  = _CREDIT_ROW_BG if is_in else _stripe_bg(r)
    amt_clr = _CREDIT_FG if is_in else _T1

    t.setItem(r, 0, _cell("—" if serial is None else str(serial)))
    t.setItem(r, 1, _cell(rec.get("date_str", "")))
    t.setItem(r, 2, _cell(rec.get("truck_no", "")))
    t.setItem(r, 3, _cell(rec.get("description", "")))
    t.setItem(r, 4, _cell(
        _kimvi_fmt_amount(amt_f),
        color=amt_clr,
        align=Qt.AlignRight | Qt.AlignVCenter,
    ))
    _apply_row_bg(t, r, row_bg)
    t.setRowHeight(r, _ROW_H)


class _KimviEntriesBase(_LiftedFiltersMixin, _FeedExportMixin, QWidget):
    _export_title = "Ahmed Kimvi"
    _export_filename = "AhmedKimvi"
    _export_headers = _KIMVI_HEADERS
    _export_row_fn = staticmethod(_kimvi_export_row)
    _export_svc = "get_kimvi_all_records"

    """Shared flat-list view for Ahmed Kimvi All Entries / Money In / Called Out tabs."""

    def __init__(
        self,
        money_in_only: bool = False,
        called_out_only: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._money_in_only = money_in_only
        self._called_out_only = called_out_only
        self._search  = ""
        self._year    = 0
        self._month   = 0
        self._loaded  = 0
        self._total   = 0
        self._loading = False
        self._build()

    def _build_filter_controls(self) -> None:
        """Create filter widgets for the parent chrome bar (not laid out here)."""
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Search truck, particulars, date…")
        self._search_edit.setMinimumWidth(220)
        self._search_edit.setMaximumWidth(320)
        self._search_edit.setStyleSheet(_input_ss())
        self._search_edit.textChanged.connect(self._on_search)

        self._year_cb = QComboBox()
        self._year_cb.addItem("All Years", 0)
        self._year_cb.setFixedWidth(110)
        self._year_cb.setStyleSheet(_input_ss())
        self._year_cb.currentIndexChanged.connect(self._on_year)

        self._month_cb = QComboBox()
        for label, val in _TOLL_MONTHS:
            self._month_cb.addItem(label, val)
        self._month_cb.setFixedWidth(130)
        self._month_cb.setStyleSheet(_input_ss())
        self._month_cb.setEnabled(False)
        self._month_cb.currentIndexChanged.connect(self._on_month)

        self._date_host = QWidget()
        self._date_host.setStyleSheet("background:transparent;")
        date_hl = QHBoxLayout(self._date_host)
        date_hl.setContentsMargins(0, 0, 0, 0)
        date_hl.setSpacing(8)
        self._from_date, self._to_date = add_from_to_editors(
            date_hl, self._reset_and_load, input_ss=_input_ss(), lbl_factory=_lbl,
            optional=True,
        )
        self._register_chrome_filters(
            self._search_edit, self._year_cb, self._month_cb, self._date_host,
        )

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        self._build_filter_controls()
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(6)

        self._summary_frame, self._in_lbl, self._out_lbl, self._bal_lbl = (
            _make_chrome_money_kpi("USD")
        )
        self._register_chrome_summary(self._summary_frame)

        self._table = _make_kimvi_table(_KIMVI_HEADERS)
        self._table.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self._sort_state = wire_feed_table_sort(
            self._table, KIMVI_SORT,
            default_field="expense_date", default_asc=False,
            on_sort_changed=_feed_sort_reload(self),
        )
        _bind_feed_columns(self._table, "kimvi")
        vl.addWidget(self._table, 1)

        self._status_lbl = _lbl("", size=11, color=_TM)
        self._status_lbl.setAlignment(Qt.AlignCenter)
        vl.addWidget(self._status_lbl)

    def refresh(self) -> None:
        asyncio.ensure_future(self._reload_years_and_data())

    async def _reload_years_and_data(self) -> None:
        from tahmeed.services import accountant_service as svc
        # Overlay before the years query so the tab never looks idle/blank.
        self._begin_feed_loading()
        try:
            years = await svc.get_kimvi_available_years()
        except Exception:
            years = []
        self._year = _populate_year_combo(self._year_cb, years, self._year)
        if self._year <= 0:
            self._month = 0
            self._month_cb.blockSignals(True)
            self._month_cb.setCurrentIndex(0)
            self._month_cb.setEnabled(False)
            self._month_cb.blockSignals(False)
        self._reset_and_load()

    def _effective_month(self) -> int:
        return self._month if self._year > 0 else 0

    def _reset_and_load(self) -> None:
        self._loaded = 0
        self._total = 0
        self._table.setRowCount(0)
        asyncio.ensure_future(self._load_initial())

    def _update_status(self) -> None:
        if self._loading:
            suffix = "  •  Loading…"
        elif self._loaded >= self._total:
            suffix = ""
        else:
            suffix = "  •  Scroll down for more"
        self._status_lbl.setText(
            f"Showing {self._loaded:,} of {self._total:,}{suffix}"
        )

    async def _load_initial(self) -> None:
        if self._loading:
            return
        self._loading = True
        self._begin_feed_loading()
        self._update_status()
        try:
            from tahmeed.services import accountant_service as svc
            month = self._effective_month()
            try:
                totals, recs, total = await asyncio.gather(
                    svc.get_kimvi_all_totals(
                        self._search, self._year, month,
                        **self._amount_filter_kw(), **self._date_kw(),
                    ),
                    svc.get_kimvi_all_records(
                        self._search, self._year, month,
                        **self._amount_filter_kw(),
                        limit=_SCROLL_CHUNK, skip=0, **self._date_kw(), **sort_kw(self._sort_state),
                    ),
                    svc.count_kimvi_all_records(
                        self._search, self._year, month,
                        **self._amount_filter_kw(), **self._date_kw(),
                    ),
                )
            except Exception:
                self._status_lbl.setText("Failed to load records.")
                return

            self._total = total
            self._append_rows(recs)
            self._loaded = len(recs)
            _set_congo_summary(
                self._in_lbl, self._out_lbl, self._bal_lbl,
                float(totals.get("money_in", 0)),
                float(totals.get("money_out", 0)),
            )
            self._update_status()

        finally:
            self._loading = False
            self._end_feed_loading()

    async def _load_more(self) -> None:
        if self._loading or self._loaded >= self._total:
            return
        self._loading = True
        self._update_status()
        from tahmeed.services import accountant_service as svc
        month = self._effective_month()
        try:
            recs = await svc.get_kimvi_all_records(
                self._search, self._year, month,
                **self._amount_filter_kw(),
                limit=_SCROLL_CHUNK, skip=self._loaded, **self._date_kw(), **sort_kw(self._sort_state),
            )
        except Exception:
            self._loading = False
            self._update_status()
            return
        if recs:
            self._append_rows(recs)
            self._loaded += len(recs)
        self._loading = False
        self._update_status()

    def _append_rows(self, recs: List[dict]) -> None:
        for rec in recs:
            r = self._table.rowCount()
            self._table.insertRow(r)
            _kimvi_fill_row(self._table, r, rec)

    def _on_scroll(self, value: int) -> None:
        bar = self._table.verticalScrollBar()
        if bar.maximum() <= 0:
            return
        if value >= bar.maximum() - 24:
            asyncio.ensure_future(self._load_more())

    def _on_search(self, text: str) -> None:
        self._search = text
        self._reset_and_load()

    def _date_kw(self) -> dict:
        if not hasattr(self, "_from_date"):
            return {}
        df, dt = read_from_to(self._from_date, self._to_date, optional=True)
        return {"date_from": df, "date_to": dt}

    def _amount_filter_kw(self) -> dict:
        return {
            "money_in_only": self._money_in_only,
            "called_out_only": self._called_out_only,
        }

    def _on_year(self, _idx: int) -> None:
        self._year = int(self._year_cb.currentData() or 0)
        has_year = self._year > 0
        self._month_cb.setEnabled(has_year)
        if not has_year:
            self._month_cb.blockSignals(True)
            self._month_cb.setCurrentIndex(0)
            self._month_cb.blockSignals(False)
            self._month = 0
        if hasattr(self, "_from_date"):
            sync_from_to(
                self._from_date, self._to_date, self._year, self._month, optional=True,
            )
        self._reset_and_load()

    def _on_month(self, _idx: int) -> None:
        self._month = int(self._month_cb.currentData() or 0)
        if hasattr(self, "_from_date"):
            sync_from_to(
                self._from_date, self._to_date, self._year, self._month, optional=True,
            )
        self._reset_and_load()

    def _clear_filters(self) -> None:
        self._year, self._month = clear_list_filters(
            search_edit=self._search_edit,
            year_cb=self._year_cb,
            month_cb=self._month_cb,
            from_edit=self._from_date,
            to_edit=self._to_date,
        )
        reset_feed_sort(self._sort_state)
        self._reset_and_load()


class _KimviAllEntries(_KimviEntriesBase):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent=parent)


class _KimviMoneyInEntries(_KimviEntriesBase):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(money_in_only=True, parent=parent)


class _KimviCalledOutEntries(_KimviEntriesBase):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(called_out_only=True, parent=parent)


class _KimviUploadBrowse(_UploadBrowseChromeMixin, QWidget):
    """Table of every Ahmed Kimvi import batch."""

    upload_clicked = Signal(object)
    delete_clicked = Signal(object)
    bulk_delete_clicked = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._uploads: List[dict] = []
        self._build()

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)

        self._park_browse_totals(_TotalsBar([
            ("balance", "Balance USD "),
            ("count",   "Total records: "),
        ], chrome=True))

        self._table = _make_kimvi_table(_KIMVI_BROWSE_HEADERS)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.setColumnWidth(1, 160)
        self._table.setColumnWidth(2, 220)
        self._table.setColumnWidth(3, 80)
        self._table.setColumnWidth(4, 80)
        self._table.setColumnWidth(5, 120)
        _bind_feed_columns(self._table, "kimvi_browse_act")
        self._finish_upload_browse_columns()
        self._table.setCursor(Qt.PointingHandCursor)
        self._table.cellClicked.connect(self._on_browse_cell_clicked)
        self._table.setContextMenuPolicy(Qt.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._on_menu)
        self._add_upload_browse_toolbar(vl)
        vl.addWidget(self._table, 1)

        hint = _lbl(
            "Click a row to open it · use Action or ribbon Delete to trash uploads.",
            size=11, color=_TM,
        )
        hint.setAlignment(Qt.AlignCenter)
        vl.addWidget(hint)

    def refresh(self) -> None:
        asyncio.ensure_future(self._load())

    async def _load(self) -> None:
        from tahmeed.services import accountant_service as svc
        _show_widget_loading(self, "Loading Ahmed Kimvi uploads…")
        try:
            uploads = await svc.get_kimvi_uploads()
            self._uploads = uploads
            self._fill(uploads)

        finally:
            _hide_widget_loading(self)

    def _fill(self, uploads: List[dict]) -> None:
        t = self._table
        t.setRowCount(0)
        total_balance = 0.0
        total_recs    = 0

        for up in uploads:
            r = t.rowCount()
            t.insertRow(r)

            import_dt = up.get("import_date")
            date_str = (
                import_dt.strftime("%d %b %Y  %H:%M")
                if isinstance(import_dt, datetime)
                else (str(import_dt) if import_dt else "—")
            )
            count   = int(up.get("record_count", 0))
            balance = float(up.get("balance_usd", 0))

            min_d = up.get("min_expense_date")
            max_d = up.get("max_expense_date")
            if isinstance(min_d, datetime) and isinstance(max_d, datetime):
                date_range = f"{min_d.strftime('%d %b %Y')} — {max_d.strftime('%d %b %Y')}"
            else:
                date_range = "—"

            t.setItem(r, 1, _cell(date_str))
            t.setItem(r, 2, _cell(up.get("source_filename") or "Unknown"))
            t.setItem(r, 3, _cell(up.get("sheet_label") or "—", align=Qt.AlignCenter | Qt.AlignVCenter))
            t.setItem(r, 4, _cell(f"{count:,}", align=Qt.AlignCenter | Qt.AlignVCenter))
            bal_color = _KIMVI_IN_FG if balance < 0 else (_RED if balance > 0 else "")
            t.setItem(r, 5, _cell(
                _kimvi_fmt_amount(balance),
                color=bal_color,
                align=Qt.AlignRight | Qt.AlignVCenter,
            ))
            t.setItem(r, 6, _cell(date_range))
            self._put_upload_row_chrome(r)
            _finish_table_row(t, r)

            total_balance += balance
            total_recs    += count

        self._totals.set_total("balance", total_balance, "Balance USD ")
        self._totals.set_total("count",   total_recs,    "")
        self._sync_bulk_delete_btn()

    def _on_menu(self, pos) -> None:
        row = self._table.rowAt(pos.y())
        if not (0 <= row < len(self._uploads)):
            return
        menu = apply_light_menu(QMenu(self))
        act = menu.addAction("Delete this upload")
        if menu.exec(self._table.viewport().mapToGlobal(pos)) == act:
            self.delete_clicked.emit(self._uploads[row])


class _KimviUploadDetail(_UploadDetailChromeMixin, _FeedExportMixin, QWidget):
    _export_title = "Ahmed Kimvi Upload"
    _export_filename = "AhmedKimvi_Upload"
    _export_headers = _KIMVI_HEADERS
    _export_row_fn = staticmethod(_kimvi_export_row)
    _export_svc = "get_kimvi_upload_records"
    _export_kind = "upload"

    """Full record table for a single Ahmed Kimvi import batch."""

    back_requested = Signal()
    delete_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._upload_id = ""
        self._upload_doc: dict = {}
        self._search    = ""
        self._loaded    = 0
        self._total     = 0
        self._loading   = False
        self._build()

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)

        self._add_upload_detail_nav(vl)
        self._summary_frame, self._in_lbl, self._out_lbl, self._bal_lbl = (
            self._park_detail_money_kpi("USD")
        )
        self._add_upload_detail_filter_row(
            vl,
            placeholder="Search truck, particulars, date…",
            on_search=self._on_search,
        )

        self._table = _make_kimvi_table(_KIMVI_HEADERS)
        self._table.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self._sort_state = wire_feed_table_sort(
            self._table, KIMVI_SORT,
            default_field="expense_date", default_asc=False,
            on_sort_changed=_feed_sort_reload(self),
        )
        _bind_feed_columns(self._table, "kimvi")
        vl.addWidget(self._table, 1)

        self._totals = _TotalsBar([("count", "Records: ")])
        vl.addWidget(self._totals)

        self._status_lbl = _lbl("", size=11, color=_TM)
        self._status_lbl.setAlignment(Qt.AlignCenter)
        vl.addWidget(self._status_lbl)

    def load_upload(self, upload_doc: dict) -> None:
        self._upload_doc = upload_doc
        self._upload_id = str(upload_doc.get("_id") or "")
        filename    = upload_doc.get("source_filename") or "Unknown file"
        sheet_label = upload_doc.get("sheet_label") or "—"
        count       = int(upload_doc.get("record_count", 0))
        money_in    = float(upload_doc.get("money_in", 0))
        money_out   = float(upload_doc.get("money_out", 0))
        import_dt   = upload_doc.get("import_date")
        date_str    = (
            import_dt.strftime("%d %b %Y")
            if isinstance(import_dt, datetime) else ""
        )

        self._crumb_lbl.setText(f"Uploads  ›  {filename}  ›  Sheet {sheet_label}")
        self._info_lbl.setText(
            f"Sheet {sheet_label}   •   {count:,} rows   •   {date_str}"
        )
        _set_congo_summary(self._in_lbl, self._out_lbl, self._bal_lbl, money_in, money_out)
        self._totals.set_total("count", count, "")

        self._search = ""
        self._search_edit.blockSignals(True)
        self._search_edit.setText("")
        self._search_edit.blockSignals(False)
        self._reset_and_load()

    def _reset_and_load(self) -> None:
        self._loaded = 0
        self._total = 0
        self._table.setRowCount(0)
        asyncio.ensure_future(self._load_initial())

    def _update_status(self) -> None:
        if self._loading:
            suffix = "  •  Loading…"
        elif self._loaded >= self._total:
            suffix = ""
        else:
            suffix = "  •  Scroll down for more"
        self._status_lbl.setText(
            f"Showing {self._loaded:,} of {self._total:,}{suffix}"
        )

    async def _load_initial(self) -> None:
        from tahmeed.services import accountant_service as svc
        if not self._upload_id or self._loading:
            return
        self._loading = True
        self._begin_feed_loading()
        self._update_status()
        try:
            try:
                recs, total = await asyncio.gather(
                    svc.get_kimvi_upload_records(
                        self._upload_id, self._search, _SCROLL_CHUNK, 0,
                        **sort_kw(self._sort_state),
                    ),
                    svc.count_kimvi_upload_records(self._upload_id, self._search),
                )
            except Exception:
                self._status_lbl.setText("Failed to load records.")
                return
            self._total = total
            self._append_rows(recs)
            self._loaded = len(recs)
            self._totals.set_total("count", total, "")
            self._update_status()

        finally:
            self._loading = False
            self._end_feed_loading()

    async def _load_more(self) -> None:
        from tahmeed.services import accountant_service as svc
        if not self._upload_id or self._loading or self._loaded >= self._total:
            return
        self._loading = True
        self._update_status()
        try:
            recs = await svc.get_kimvi_upload_records(
                self._upload_id, self._search, _SCROLL_CHUNK, self._loaded,
                **sort_kw(self._sort_state),
            )
        except Exception:
            self._loading = False
            self._update_status()
            return
        if recs:
            self._append_rows(recs)
            self._loaded += len(recs)
        self._totals.set_total("count", self._total, "")
        self._loading = False
        self._update_status()

    def _append_rows(self, recs: List[dict]) -> None:
        for rec in recs:
            r = self._table.rowCount()
            self._table.insertRow(r)
            _kimvi_fill_row(self._table, r, rec)

    def _on_scroll(self, value: int) -> None:
        bar = self._table.verticalScrollBar()
        if bar.maximum() <= 0:
            return
        if value >= bar.maximum() - 24:
            asyncio.ensure_future(self._load_more())

    def _on_search(self, text: str) -> None:
        self._search = text
        self._reset_and_load()


class AhmedKimviWidget(_FeedRibbonPageMixin, QWidget):
    """
    Ahmed Kimvi (Klesa) main page.

    Tabs: All Entries, Money In, Called Out, Uploads, Skipped.
    Chrome: title + QB-style ribbon + filters left / tabs right.
    """

    _ribbon_uploads_tab = 3
    _ribbon_filter_tab_indexes = {0, 1, 2}

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # Dashboard shows this shell first, then schedule_call(refresh) so the
        # tab switch is instant — do not load data inside __init__.
        self._build()

    def _build(self) -> None:
        from tahmeed.ui.widgets.feed_ribbon_toolbar import FeedRibbonToolbar

        self.setStyleSheet(f"background:{_BG};")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(16, 12, 16, 12)
        vl.setSpacing(8)

        vl.addWidget(_PageHeader("Ahmed Kimvi (Klesa)", "mdi.account-cash"))

        self._ribbon = FeedRibbonToolbar(
            import_label="Import Latest\nSheet",
            import_tip="Import the latest sheet from an Ahmed Kimvi workbook",
            bulk_import_label="Bulk Import\nAll Sheets",
        )
        self._wire_feed_ribbon()
        vl.addWidget(self._ribbon)

        self._tabs = _SegmentTabBar(
            ["All Entries", "Money In", "Called Out", "Uploads", "Skipped"],
            stretch=False,
        )
        chrome, self._chrome_filters = _make_feed_chrome_bar(self._tabs)
        vl.addWidget(chrome)

        self._main_stack = QStackedWidget()
        self._main_stack.setStyleSheet("background:transparent;")

        self._all_entries = _KimviAllEntries()
        self._main_stack.addWidget(self._all_entries)

        self._money_in = _KimviMoneyInEntries()
        self._main_stack.addWidget(self._money_in)

        self._called_out = _KimviCalledOutEntries()
        self._main_stack.addWidget(self._called_out)

        upload_host = QWidget()
        upload_host.setStyleSheet("background:transparent;")
        upload_vl = QVBoxLayout(upload_host)
        upload_vl.setContentsMargins(0, 0, 0, 0)
        upload_vl.setSpacing(0)

        self._upload_stack = QStackedWidget()
        self._upload_stack.setStyleSheet("background:transparent;")

        self._browse = _KimviUploadBrowse()
        self._browse.upload_clicked.connect(self._show_detail)
        self._browse.delete_clicked.connect(self._on_delete_upload)
        self._browse.bulk_delete_clicked.connect(self._on_bulk_delete_uploads)
        self._upload_stack.addWidget(self._browse)

        self._detail = _KimviUploadDetail()
        self._detail.back_requested.connect(self._show_browse)
        self._detail.delete_requested.connect(self._on_delete_upload)
        self._upload_stack.addWidget(self._detail)

        upload_vl.addWidget(self._upload_stack, 1)
        self._main_stack.addWidget(upload_host)

        from tahmeed.ui.accountant.skipped_trucks_tab import SkippedTrucksTab
        self._skipped = SkippedTrucksTab("ahmed_kimvi")
        _bind_skipped_segment_badge(
            self._tabs, 4, self._skipped, feed_key="ahmed_kimvi"
        )
        self._main_stack.addWidget(self._skipped)

        self._tabs.tab_changed.connect(self._on_main_tab)
        vl.addWidget(self._main_stack, 1)
        self._sync_chrome_for_tab(0)

    def _on_main_tab(self, idx: int) -> None:
        self._main_stack.setCurrentIndex(idx)
        self._sync_chrome_for_tab(idx)
        if idx == 1:
            self._money_in.refresh()
        elif idx == 2:
            self._called_out.refresh()
        elif idx == 3:
            self._show_browse()
        elif idx == 4:
            self._skipped.refresh()

    def refresh(self) -> None:
        # Default pane only — other tabs refresh on first visit via _on_main_tab.
        self._all_entries.refresh()

    def _show_browse(self) -> None:
        self._upload_stack.setCurrentIndex(0)
        self._browse.refresh()
        self._sync_upload_chrome()

    def _show_detail(self, upload_doc: dict) -> None:
        self._tabs.set_index(3, emit=False)
        self._main_stack.setCurrentIndex(3)
        self._upload_stack.setCurrentIndex(1)
        self._detail.load_upload(upload_doc)
        self._sync_upload_chrome()

    def _download_template(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Import Template",
            "Ahmed_Kimvi_Import_Template.xlsx",
            "Excel Files (*.xlsx)",
        )
        if not path:
            return
        try:
            _write_xlsx_template(path, "", _KIMVI_HEADERS)
            QMessageBox.information(
                self, "Template Saved",
                f"Empty template saved to:\n{path}\n\n"
                "Fill in your data using the column headers shown, then import the file.",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Template Error", str(exc))

    def _open_import(self) -> None:
        from tahmeed.services import accountant_service as svc
        dlg = BulkSheetImportDialog(
            title="Import Sheets — Ahmed Kimvi (Klesa)",
            hint=(
                "Choose which sheets to import. "
                "The last sheet is pre-selected — use Select All New, Select Last, "
                "or tick individual sheets. Already uploaded sheets stay blocked."
            ),
            parse_all_fn=_parse_kimvi_all_sheets,
            existing_fn=svc.kimvi_existing_sheet_labels,
            save_fn=svc.save_kimvi_import,
            feed_key="ahmed_kimvi",
            initial_selection="last",
            parent=self,
        )
        dlg.imported.connect(self._on_bulk_imported)
        dlg.exec()

    def _on_imported(self, n: int) -> None:
        skipped = int(getattr(self.sender(), "_last_skipped", 0) or 0)
        msg = f"Imported {n:,} rows."
        if skipped:
            msg += f"\n{skipped:,} parked in Skipped for follow-up."
        QMessageBox.information(self, "Import Complete", msg)
        self._all_entries.refresh()
        self._money_in.refresh()
        self._called_out.refresh()
        self._show_browse()
        if skipped:
            self._tabs.set_index(4)
            self._skipped.refresh()
        else:
            self._tabs.set_index(3)

    def _open_bulk_import(self) -> None:
        from tahmeed.services import accountant_service as svc
        dlg = BulkSheetImportDialog(
            title="Bulk Import — Ahmed Kimvi (Klesa)",
            hint=(
                "Every sheet in the workbook is listed. "
                "All new sheets are pre-selected — adjust with Select All New, "
                "Select Last, Clear, or individual checkboxes. "
                "Already uploaded sheets are skipped."
            ),
            parse_all_fn=_parse_kimvi_all_sheets,
            existing_fn=svc.kimvi_existing_sheet_labels,
            save_fn=svc.save_kimvi_import,
            feed_key="ahmed_kimvi",
            initial_selection="all",
            parent=self,
        )
        dlg.imported.connect(self._on_bulk_imported)
        dlg.exec()

    def _on_bulk_imported(self, sheets: int, rows: int) -> None:
        skipped = int(getattr(self.sender(), "_last_skipped", 0) or 0)
        msg = (
            f"Imported {sheets:,} sheet{'s' if sheets != 1 else ''} ({rows:,} rows)."
        )
        if skipped:
            msg += f"\n{skipped:,} parked in Skipped for follow-up."
        QMessageBox.information(self, "Bulk Import Complete", msg)
        self._all_entries.refresh()
        self._money_in.refresh()
        self._called_out.refresh()
        self._show_browse()
        if skipped:
            self._tabs.set_index(4)
            self._skipped.refresh()
        else:
            self._tabs.set_index(3)

    def _on_delete_upload(self, upload_doc: dict) -> None:
        from tahmeed.ui.accountant.feed_upload_actions import confirm_move_upload_to_trash
        upload_id = str(upload_doc.get("_id") or "")
        if not upload_id:
            return
        filename = str(upload_doc.get("source_filename") or "Unknown file")
        sheet_label = upload_doc.get("sheet_label") or "—"
        count = int(upload_doc.get("record_count", 0))
        label = f'{filename} / {sheet_label}'
        if not confirm_move_upload_to_trash(self, filename=label, count=count):
            return
        from tahmeed.ui.async_utils import schedule_coro
        schedule_coro(self._delete_upload(upload_id, label))

    async def _delete_upload(self, upload_id: str, filename: str = "") -> None:
        from tahmeed.ui.accountant.feed_upload_actions import soft_delete_upload_with_undo

        def _done() -> None:
            self._all_entries.refresh()
            self._money_in.refresh()
            self._called_out.refresh()
            self._show_browse()

        await soft_delete_upload_with_undo(
            self,
            feed_slug="kimvi",
            upload_id=upload_id,
            filename=filename,
            on_done=_done,
        )


    def _on_bulk_delete_uploads(self, docs: list) -> None:
        def _done() -> None:
            self._all_entries.refresh()
            self._money_in.refresh()
            self._called_out.refresh()
            self._show_browse()

        _start_bulk_upload_delete(
            self,
            docs,
            feed_slug="kimvi",
            on_done=_done,
        )

# ═══════════════════════════════════════════════════════════════════════════════
#  5. ZambiaParkingWidget  — weekly statement import, upload browse + detail
# ═══════════════════════════════════════════════════════════════════════════════

_ZAMBIA_PARK_HEADERS = [
    "DATE", "TYPE", "PLATE NUM.", "TICKET NO.", "DEBIT", "CREDIT", "BALANCE", "HEADING TO",
]

_ZAMBIA_BROWSE_HEADERS = upload_browse_headers([
    "UPLOAD DATE", "FILE NAME", "SHEET", "RECORDS", "CLOSING BAL (ZMW)", "DATE RANGE",
])


def _zambia_to_float(val) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _zambia_is_balance_row(type_str: str) -> bool:
    upper = type_str.upper()
    return (
        "CLOSING" in upper
        or "OPENING" in upper
        or upper in ("OB", "OPENING BALANCE")
    )


def _parse_zambia_parking_sheet(ws, sheet_label: str = "") -> List[dict]:
    """Parse one Zambia Parking weekly worksheet into row dicts."""
    rows = list(ws.iter_rows(values_only=True))
    if len(rows) < 3:
        return []

    records: List[dict] = []
    for row_idx, row in enumerate(rows[2:], start=3):
        if not any(c is not None for c in row):
            continue

        dt          = row[0] if len(row) > 0 else None
        typ         = row[1] if len(row) > 1 else None
        plate       = row[2] if len(row) > 2 else None
        ticket      = row[3] if len(row) > 3 else None
        debit       = row[4] if len(row) > 4 else None
        credit      = row[5] if len(row) > 5 else None
        balance     = row[6] if len(row) > 6 else None
        heading     = row[7] if len(row) > 7 else None

        type_str = str(typ).strip() if typ is not None else ""

        transaction_date = parse_excel_date(dt)
        date_str = (
            format_excel_date(transaction_date, "%d %b %Y")
            if transaction_date is not None
            else (str(dt).strip() if dt is not None else "")
        )

        ticket_str = ""
        if ticket is not None and str(ticket).strip():
            if isinstance(ticket, float) and ticket == int(ticket):
                ticket_str = str(int(ticket))
            else:
                ticket_str = str(ticket).strip()

        records.append({
            "date":              date_str,
            "transaction_date":  transaction_date,
            "type":              type_str,
            "plate_num":         str(plate).strip() if plate is not None else "",
            "ticket_no":         ticket_str,
            "debit":             _zambia_to_float(debit),
            "credit":            _zambia_to_float(credit),
            "balance":           _zambia_to_float(balance),
            "heading_to":        str(heading).strip() if heading is not None else "",
            "is_balance_row":    _zambia_is_balance_row(type_str),
            "sheet_label":       sheet_label,
            "row_index":         row_idx,
            "feed_type":         "zambia_parking",
        })

    return records


def _parse_zambia_last_sheet(
    path: str,
    progress: Optional[Callable[[str, int, int], None]] = None,
) -> Tuple[str, List[dict]]:
    """Read only the last worksheet from a Zambia Parking workbook."""
    if not _HAS_OPENPYXL:
        raise RuntimeError("openpyxl is required to import Zambia Parking Excel files.")

    _report_parse_progress(progress, "Opening workbook…", 0, 2)
    wb = openpyxl.load_workbook(path, data_only=True)
    if not wb.sheetnames:
        _report_parse_progress(progress, "No sheets found", 2, 2)
        return "", []

    sheet_name = wb.sheetnames[-1]
    _report_parse_progress(progress, f"Parsing sheet: {sheet_name}", 1, 2)
    records = _parse_zambia_parking_sheet(wb[sheet_name], sheet_name)
    _report_parse_progress(
        progress,
        f"Read {len(records):,} rows from {sheet_name}",
        2,
        2,
    )
    return sheet_name, records


def _parse_zambia_all_sheets(
    path: str,
    progress: Optional[Callable[[str, int, int], None]] = None,
) -> List[dict]:
    """Parse every worksheet in a Zambia Parking workbook."""
    if not _HAS_OPENPYXL:
        raise RuntimeError("openpyxl is required to import Zambia Parking Excel files.")

    _report_parse_progress(progress, "Opening workbook…", 0, 1)
    wb = openpyxl.load_workbook(path, data_only=True)
    names = list(wb.sheetnames)
    n = max(1, len(names))
    _report_parse_progress(progress, f"Loaded {len(names):,} sheet(s)…", 0, n)
    batches: List[dict] = []
    for i, sheet_name in enumerate(names):
        records = _parse_zambia_parking_sheet(wb[sheet_name], sheet_name)
        if records:
            batches.append({"sheet_label": sheet_name, "records": records})
        _report_parse_progress(
            progress,
            f"Parsing sheet {i + 1:,} of {len(names):,}: {sheet_name}",
            i + 1,
            n,
        )
    return batches


def _zambia_batch_balance(records: List[dict]) -> float:
    for rec in reversed(records):
        bal = rec.get("balance")
        if bal is not None:
            try:
                return float(bal)
            except (TypeError, ValueError):
                continue
    return 0.0


def _zambia_fill_row(t: QTableWidget, r: int, rec: dict) -> None:
    """Populate one Zambia Parking row."""
    is_balance = rec.get("is_balance_row") or _zambia_is_balance_row(rec.get("type", ""))
    row_bg     = _BLUE_L if is_balance else None

    t.setItem(r, 0, _cell(rec.get("date", "")))
    t.setItem(r, 1, _cell(rec.get("type", "")))
    t.setItem(r, 2, _cell(rec.get("plate_num", "")))
    t.setItem(r, 3, _cell(rec.get("ticket_no", "")))
    t.setItem(r, 4, _cell(
        _fmt_num(rec.get("debit"), "ZMW ", 0) if rec.get("debit") is not None else "—",
    ))
    credit = rec.get("credit")
    t.setItem(r, 5, _cell(
        _fmt_num(credit, "ZMW ", 0) if credit is not None else "—",
        color=_GREEN if credit else "",
    ))
    t.setItem(r, 6, _cell(
        _fmt_num(rec.get("balance"), "ZMW ", 0) if rec.get("balance") is not None else "—",
    ))
    t.setItem(r, 7, _cell(rec.get("heading_to", "")))
    _finish_table_row(t, r, row_bg)


def _set_zambia_summary(
    in_lbl: QLabel, out_lbl: QLabel, bal_lbl: QLabel,
    total_credit: float, total_debit: float,
) -> None:
    balance = total_credit - total_debit
    compact = bool(getattr(in_lbl, "_chrome_kpi", False))
    if compact:
        in_lbl.setText(f"In ZMW {_fmt_num(total_credit, '', 0)}")
        out_lbl.setText(f"Out ZMW {_fmt_num(total_debit, '', 0)}")
        bal_lbl.setText(f"Bal ZMW {_fmt_num(balance, '', 0)}")
        bal_size = _RIBBON_KPI_FONT
    else:
        in_lbl.setText(f"Money In: ZMW {_fmt_num(total_credit, '', 0)}")
        out_lbl.setText(f"Money Out: ZMW {_fmt_num(total_debit, '', 0)}")
        bal_lbl.setText(f"Balance: ZMW {_fmt_num(balance, '', 0)}")
        bal_size = "12px"
    bal_color = _GREEN if balance > 0 else (_RED if balance < 0 else _T1)
    bal_lbl.setStyleSheet(
        f"color:{bal_color};font-size:{bal_size};font-weight:700;"
        "font-family:'Segoe UI';background:transparent;padding:0;margin:0;"
    )


class _ZambiaParkingEntriesBase(_LiftedFiltersMixin, _FeedExportMixin, QWidget):
    _export_title = "Zambia Parking"
    _export_filename = "ZambiaParking"
    _export_headers = _ZAMBIA_PARK_HEADERS
    _export_row_fn = staticmethod(_zambia_export_row)
    _export_svc = "get_zambia_parking_all_records"

    """Shared flat-list view for Zambia Parking All Entries / Money In tabs."""

    def __init__(self, credit_only: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._credit_only = credit_only
        self._search  = ""
        self._year    = 0
        self._month   = 0
        self._loaded  = 0
        self._total   = 0
        self._loading = False
        self._build()

    def _build_filter_controls(self) -> None:
        """Create filter widgets for the parent chrome bar (not laid out here)."""
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Search plate, ticket, destination, type…")
        self._search_edit.setMinimumWidth(220)
        self._search_edit.setMaximumWidth(320)
        self._search_edit.setStyleSheet(_input_ss())
        self._search_edit.textChanged.connect(self._on_search)

        self._year_cb = QComboBox()
        self._year_cb.addItem("All Years", 0)
        self._year_cb.setFixedWidth(110)
        self._year_cb.setStyleSheet(_input_ss())
        self._year_cb.currentIndexChanged.connect(self._on_year)

        self._month_cb = QComboBox()
        for label, val in _TOLL_MONTHS:
            self._month_cb.addItem(label, val)
        self._month_cb.setFixedWidth(130)
        self._month_cb.setStyleSheet(_input_ss())
        self._month_cb.setEnabled(False)
        self._month_cb.currentIndexChanged.connect(self._on_month)

        self._date_host = QWidget()
        self._date_host.setStyleSheet("background:transparent;")
        date_hl = QHBoxLayout(self._date_host)
        date_hl.setContentsMargins(0, 0, 0, 0)
        date_hl.setSpacing(8)
        self._from_date, self._to_date = add_from_to_editors(
            date_hl, self._reset_and_load, input_ss=_input_ss(), lbl_factory=_lbl,
            optional=True,
        )
        self._register_chrome_filters(
            self._search_edit, self._year_cb, self._month_cb, self._date_host,
        )

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        self._build_filter_controls()
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(6)

        self._summary_frame, self._in_lbl, self._out_lbl, self._bal_lbl = (
            _make_chrome_money_kpi("ZMW")
        )
        self._register_chrome_summary(self._summary_frame)

        self._table = _make_table(_ZAMBIA_PARK_HEADERS)
        self._table.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self._sort_state = wire_feed_table_sort(
            self._table, ZAMBIA_PARKING_SORT,
            default_field="transaction_date", default_asc=False,
            on_sort_changed=_feed_sort_reload(self),
        )
        _bind_feed_columns(self._table, "zambia")
        vl.addWidget(self._table, 1)

        self._status_lbl = _lbl("", size=11, color=_TM)
        self._status_lbl.setAlignment(Qt.AlignCenter)
        vl.addWidget(self._status_lbl)

    def refresh(self) -> None:
        asyncio.ensure_future(self._reload_years_and_data())

    async def _reload_years_and_data(self) -> None:
        from tahmeed.services import accountant_service as svc
        # Overlay before the years query so the tab never looks idle/blank.
        self._begin_feed_loading()
        try:
            years = await svc.get_zambia_parking_available_years()
        except Exception:
            years = []
        self._year = _populate_year_combo(self._year_cb, years, self._year)
        if self._year <= 0:
            self._month = 0
            self._month_cb.blockSignals(True)
            self._month_cb.setCurrentIndex(0)
            self._month_cb.setEnabled(False)
            self._month_cb.blockSignals(False)
        self._reset_and_load()

    def _effective_month(self) -> int:
        return self._month if self._year > 0 else 0

    def _reset_and_load(self) -> None:
        self._loaded = 0
        self._total = 0
        self._table.setRowCount(0)
        asyncio.ensure_future(self._load_initial())

    def _update_status(self) -> None:
        if self._loading:
            suffix = "  •  Loading…"
        elif self._loaded >= self._total:
            suffix = ""
        else:
            suffix = "  •  Scroll down for more"
        self._status_lbl.setText(
            f"Showing {self._loaded:,} of {self._total:,}{suffix}"
        )

    async def _load_initial(self) -> None:
        if self._loading:
            return
        self._loading = True
        self._begin_feed_loading()
        self._update_status()
        try:
            from tahmeed.services import accountant_service as svc
            month = self._effective_month()
            try:
                totals, recs, total = await asyncio.gather(
                    svc.get_zambia_parking_all_totals(
                        self._search, self._year, month,
                        credit_only=self._credit_only, **self._date_kw(),
                    ),
                    svc.get_zambia_parking_all_records(
                        self._search, self._year, month,
                        credit_only=self._credit_only,
                        limit=_SCROLL_CHUNK, skip=0, **self._date_kw(), **sort_kw(self._sort_state),
                    ),
                    svc.count_zambia_parking_all_records(
                        self._search, self._year, month,
                        credit_only=self._credit_only, **self._date_kw(),
                    ),
                )
            except Exception:
                self._status_lbl.setText("Failed to load records.")
                return

            self._total = total
            self._append_rows(recs)
            self._loaded = len(recs)
            _set_zambia_summary(
                self._in_lbl, self._out_lbl, self._bal_lbl,
                float(totals.get("total_credit", 0)),
                float(totals.get("total_debit", 0)),
            )
            self._update_status()

        finally:
            self._loading = False
            self._end_feed_loading()

    async def _load_more(self) -> None:
        if self._loading or self._loaded >= self._total:
            return
        self._loading = True
        self._update_status()
        from tahmeed.services import accountant_service as svc
        month = self._effective_month()
        try:
            recs = await svc.get_zambia_parking_all_records(
                self._search, self._year, month,
                credit_only=self._credit_only,
                limit=_SCROLL_CHUNK, skip=self._loaded, **self._date_kw(), **sort_kw(self._sort_state),
            )
        except Exception:
            self._loading = False
            self._update_status()
            return
        if recs:
            self._append_rows(recs)
            self._loaded += len(recs)
        self._loading = False
        self._update_status()

    def _append_rows(self, recs: List[dict]) -> None:
        for rec in recs:
            r = self._table.rowCount()
            self._table.insertRow(r)
            _zambia_fill_row(self._table, r, rec)

    def _on_scroll(self, value: int) -> None:
        bar = self._table.verticalScrollBar()
        if bar.maximum() <= 0:
            return
        if value >= bar.maximum() - 24:
            asyncio.ensure_future(self._load_more())

    def _on_search(self, text: str) -> None:
        self._search = text
        self._reset_and_load()

    def _date_kw(self) -> dict:
        if not hasattr(self, "_from_date"):
            return {}
        df, dt = read_from_to(self._from_date, self._to_date, optional=True)
        return {"date_from": df, "date_to": dt}

    def _on_year(self, _idx: int) -> None:
        self._year = int(self._year_cb.currentData() or 0)
        has_year = self._year > 0
        self._month_cb.setEnabled(has_year)
        if not has_year:
            self._month_cb.blockSignals(True)
            self._month_cb.setCurrentIndex(0)
            self._month_cb.blockSignals(False)
            self._month = 0
        if hasattr(self, "_from_date"):
            sync_from_to(
                self._from_date, self._to_date, self._year, self._month, optional=True,
            )
        self._reset_and_load()

    def _on_month(self, _idx: int) -> None:
        self._month = int(self._month_cb.currentData() or 0)
        if hasattr(self, "_from_date"):
            sync_from_to(
                self._from_date, self._to_date, self._year, self._month, optional=True,
            )
        self._reset_and_load()

    def _clear_filters(self) -> None:
        self._year, self._month = clear_list_filters(
            search_edit=self._search_edit,
            year_cb=self._year_cb,
            month_cb=self._month_cb,
            from_edit=self._from_date,
            to_edit=self._to_date,
        )
        reset_feed_sort(self._sort_state)
        self._reset_and_load()


class _ZambiaParkingAllEntries(_ZambiaParkingEntriesBase):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(credit_only=False, parent=parent)


class _ZambiaParkingMoneyInEntries(_ZambiaParkingEntriesBase):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(credit_only=True, parent=parent)


class ZambiaParkingImportDialog(QDialog):
    """Import the last worksheet from a Zambia Parking weekly statement."""

    imported = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._upload_id       = str(uuid.uuid4())
        self._source_filename = ""
        self._sheet_label     = ""
        self._records: List[dict] = []
        self._already_exists  = False
        self._matching_uploads: List[dict] = []
        self._all_file_records: List[dict] = []

        self.setWindowTitle("Import — Zambia Parking")
        self.setMinimumWidth(720)
        self.setStyleSheet(f"background:{_WHITE};")
        self._build()

    def _build(self) -> None:
        vl = QVBoxLayout(self)
        vl.setSpacing(12)
        vl.setContentsMargins(20, 20, 20, 20)

        hint = _lbl(
            "Only the last sheet in the workbook will be imported "
            "(one weekly statement per upload).",
            size=12, color=_T2,
        )
        vl.addWidget(hint)

        self._drop = _DropZone()
        self._drop.file_dropped.connect(self._on_file)
        vl.addWidget(self._drop)

        self._browse_row = QWidget()
        self._browse_row.setStyleSheet("background:transparent;")
        brl = QHBoxLayout(self._browse_row)
        brl.setContentsMargins(0, 0, 0, 0)
        browse_btn = _btn("Browse File", "mdi.folder-open-outline", primary=False)
        browse_btn.clicked.connect(self._browse)
        brl.addStretch()
        brl.addWidget(browse_btn)
        vl.addWidget(self._browse_row)

        self._stats_lbl = _lbl("No file loaded.", size=12, color=_T2)
        vl.addWidget(self._stats_lbl)
        vl.addWidget(_hsep())

        preview_title = _lbl("Preview (first 10 rows)", size=12, weight=600)
        vl.addWidget(preview_title)

        self._preview_tbl = _make_table(_ZAMBIA_PARK_HEADERS)
        self._preview_tbl.setMinimumHeight(200)
        vl.addWidget(self._preview_tbl)
        vl.addWidget(_hsep())

        btn_row = QWidget()
        btn_row.setStyleSheet("background:transparent;")
        bbl = QHBoxLayout(btn_row)
        bbl.setContentsMargins(0, 0, 0, 0)

        self._review_dupes_btn = _btn(
            "Review Prior Upload", "mdi.file-search-outline", primary=False
        )
        self._review_dupes_btn.setEnabled(False)
        self._review_dupes_btn.clicked.connect(self._open_duplicate_review)
        bbl.addWidget(self._review_dupes_btn)
        bbl.addStretch()

        cancel_btn = _btn("Cancel", primary=False)
        cancel_btn.clicked.connect(self.reject)
        bbl.addWidget(cancel_btn)

        self._import_btn = _btn("Import Sheet", "mdi.check-circle-outline")
        self._import_btn.setEnabled(False)
        self._import_btn.clicked.connect(self._do_import)
        bbl.addWidget(self._import_btn)
        vl.addWidget(btn_row)

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Open Zambia Parking Workbook", "", "Excel (*.xlsx *.xls)"
        )
        if path:
            self._drop.set_path(path)
            self._on_file(path)

    def _on_file(self, path: str) -> None:
        from tahmeed.ui.widgets.upload_busy import UploadBusy

        self._stats_lbl.setText("Reading file…")
        self._source_filename = Path(path).name
        busy = UploadBusy(self, f"Reading {Path(path).name}…", title="Import")
        busy.__enter__()
        try:
            def on_progress(message: str, value: int, maximum: int) -> None:
                busy.update(message, value=value, maximum=maximum)

            sheet_label, records = _parse_zambia_last_sheet(path, progress=on_progress)
        except Exception as exc:
            busy.close()
            self._stats_lbl.setText(f"Error reading file: {exc}")
            self._import_btn.setEnabled(False)
            return

        self._sheet_label = sheet_label
        self._records = records
        asyncio.ensure_future(self._check_sheet(sheet_label, records, busy=busy))

    async def _check_sheet(self, sheet_label: str, records: List[dict], busy=None) -> None:
        from tahmeed.services import accountant_service as svc

        can_review = False
        try:
            if busy is not None:
                busy.update("Checking for prior uploads…", value=1, maximum=2)
                await busy.tick()

            self._all_file_records = list(records)
            self._matching_uploads: List[dict] = []

            matching: List[dict] = []
            if records:
                try:
                    matching = await svc.zambia_exact_content_already_uploaded(records)
                except Exception:
                    matching = []
            self._matching_uploads = matching

            already = bool(matching)
            self._already_exists = already
            self._records = [] if already else list(records)

            total_debit  = sum(r.get("debit") or 0 for r in records)
            total_credit = sum(r.get("credit") or 0 for r in records)
            closing_bal  = _zambia_batch_balance(records)

            can_review = bool(matching)
            self._review_dupes_btn.setEnabled(can_review)
            self._review_dupes_btn.setText(
                f"Review Prior Upload ({len(matching):,})" if matching else "Review Prior Upload"
            )

            if busy is not None:
                busy.update("Building preview…", value=2, maximum=2)
                await busy.tick()

            if already:
                names = ", ".join(
                    (u.get("source_filename") or u.get("sheet_label") or "prior upload")
                    for u in matching[:3]
                )
                self._stats_lbl.setText(
                    f"Already imported — same statement content as {names}"
                    f"{'…' if len(matching) > 3 else ''}. Import blocked "
                    f"(open the prior upload instead). Trucks are not checked "
                    f"until the file is new."
                )
                self._import_btn.setEnabled(False)
                self._import_btn.setText("Already Uploaded")
            elif not records:
                self._stats_lbl.setText(
                    f"Last sheet \"{sheet_label}\" has no data rows to import."
                )
                self._import_btn.setEnabled(False)
                self._import_btn.setText("Import Sheet")
            else:
                self._stats_lbl.setText(
                    f"Last sheet: {sheet_label}     "
                    f"Rows: {len(records):,}     "
                    f"Debit: ZMW {total_debit:,.0f}     "
                    f"Credit: ZMW {total_credit:,.0f}     "
                    f"Closing: ZMW {closing_bal:,.0f}"
                )
                self._import_btn.setEnabled(True)
                self._import_btn.setText(f"Import {len(records):,} Rows")

            t = self._preview_tbl
            t.setRowCount(0)
            preview_src = [] if already else records
            for rec in preview_src[:10]:
                row = t.rowCount()
                t.insertRow(row)
                _zambia_fill_row(t, row, rec)
            _hide_import_upload_chrome(self._drop, self._browse_row)
        finally:
            if busy is not None:
                busy.close()

        if can_review:
            from tahmeed.ui.async_utils import schedule_call
            schedule_call(self._open_duplicate_review)

    def _open_duplicate_review(self) -> None:
        from tahmeed.ui.dialogs.zambia_duplicate_review_dialog import (
            ZambiaDuplicateReviewDialog,
        )

        if not getattr(self, "_matching_uploads", None):
            return
        dlg = ZambiaDuplicateReviewDialog(
            self._matching_uploads,
            sheet_label=self._sheet_label,
            source_filename=self._source_filename,
            row_count=len(self._all_file_records or self._records or []),
            parent=self,
        )
        dlg.exec()

    def _do_import(self) -> None:
        if self._already_exists or not self._records:
            return
        self._import_btn.setEnabled(False)
        self._import_btn.setText("Importing…")
        asyncio.ensure_future(self._async_import())

    async def _async_import(self) -> None:
        from tahmeed.services import accountant_service as svc
        from tahmeed.ui.accountant.import_truck_gate import run_import_truck_gate
        from tahmeed.ui.async_utils import pause_background_polls
        from tahmeed.ui.widgets.upload_busy import UploadBusy

        docs = []
        for rec in self._records:
            doc = dict(rec)
            doc["sheet_label"]     = self._sheet_label
            doc["upload_id"]       = self._upload_id
            doc["source_filename"] = self._source_filename
            docs.append(doc)

        with pause_background_polls(self):
            try:
                # Exact whole-file content only — no ticket-level filtering.
                matching = await svc.zambia_exact_content_already_uploaded(docs)
                if matching:
                    self._matching_uploads = matching
                    QMessageBox.warning(
                        self,
                        "Already Uploaded",
                        "Already imported — this exact statement content is already "
                        "in the system.\n\nImport is blocked. Open the prior upload "
                        "instead of importing again.",
                    )
                    self._import_btn.setEnabled(False)
                    self._import_btn.setText("Already Uploaded")
                    self._review_dupes_btn.setEnabled(True)
                    return

                gate = await run_import_truck_gate(
                    self,
                    docs,
                    feed_key="zambia_parking",
                    upload_id=self._upload_id,
                    source_filename=self._source_filename,
                    sheet_label=self._sheet_label,
                    can_add=True,
                )
                if gate.aborted:
                    self._import_btn.setEnabled(True)
                    self._import_btn.setText(f"Import {len(self._records):,} Rows")
                    return
                self._last_skipped = gate.skipped_count
                if not gate.rows:
                    if gate.skipped_count:
                        QMessageBox.information(
                            self,
                            "Import",
                            f"No rows imported. {gate.skipped_count:,} parked in Skipped.",
                        )
                        self.imported.emit(0)
                        self.accept()
                    else:
                        self._import_btn.setEnabled(True)
                        self._import_btn.setText(f"Import {len(self._records):,} Rows")
                    return
                # Hash the full file body (before truck skips) so re-upload is blocked.
                file_hash = svc.zambia_batch_content_hash(self._all_file_records or docs)
                for row in gate.rows:
                    row["content_hash"] = file_hash
                total = len(gate.rows)
                with UploadBusy(
                    self, f"Saving {total:,} rows…", title="Import"
                ) as busy:
                    async def _on_progress(done: int, tot: int) -> None:
                        busy.update(
                            f"Saving {done:,} of {tot:,} rows…",
                            value=done,
                            maximum=max(1, tot),
                        )
                        await busy.tick()

                    busy.update(f"Saving 0 of {total:,} rows…", value=0, maximum=max(1, total))
                    await busy.tick()
                    saved = await svc.save_imported_feed(
                        gate.rows, progress=_on_progress
                    )
                self.imported.emit(saved)
                self.accept()
            except Exception as exc:
                QMessageBox.critical(self, "Import Error", str(exc))
                self._import_btn.setEnabled(True)
                self._import_btn.setText(f"Import {len(self._records):,} Rows")


class _ZambiaParkingUploadBrowse(_UploadBrowseChromeMixin, QWidget):
    upload_clicked = Signal(object)
    delete_clicked = Signal(object)
    bulk_delete_clicked = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._uploads: List[dict] = []
        self._build()

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)

        self._park_browse_totals(_TotalsBar([
            ("balance", "Closing bal: ZMW "),
            ("count",   "Total records: "),
        ], chrome=True))

        self._table = _make_table(_ZAMBIA_BROWSE_HEADERS)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.setColumnWidth(1, 160)
        self._table.setColumnWidth(2, 220)
        self._table.setColumnWidth(3, 80)
        self._table.setColumnWidth(4, 80)
        self._table.setColumnWidth(5, 130)
        _bind_feed_columns(self._table, "zambia_browse_act")
        self._finish_upload_browse_columns()
        self._table.setCursor(Qt.PointingHandCursor)
        self._table.cellClicked.connect(self._on_browse_cell_clicked)
        self._table.setContextMenuPolicy(Qt.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._on_menu)
        self._add_upload_browse_toolbar(vl)
        vl.addWidget(self._table, 1)

        hint = _lbl(
            "Click a row to open it · use Action or ribbon Delete to trash uploads.",
            size=11, color=_TM,
        )
        hint.setAlignment(Qt.AlignCenter)
        vl.addWidget(hint)

    def refresh(self) -> None:
        asyncio.ensure_future(self._load())

    async def _load(self) -> None:
        from tahmeed.services import accountant_service as svc
        _show_widget_loading(self, "Loading Zambia parking uploads…")
        try:
            uploads = await svc.get_zambia_parking_uploads()
            self._uploads = uploads
            self._fill(uploads)

        finally:
            _hide_widget_loading(self)

    def _fill(self, uploads: List[dict]) -> None:
        t = self._table
        t.setRowCount(0)
        total_balance = 0.0
        total_recs    = 0

        for up in uploads:
            r = t.rowCount()
            t.insertRow(r)

            import_dt = up.get("import_date")
            date_str = (
                import_dt.strftime("%d %b %Y  %H:%M")
                if isinstance(import_dt, datetime)
                else (str(import_dt) if import_dt else "—")
            )
            count         = int(up.get("record_count", 0))
            closing_bal   = float(up.get("closing_balance", 0) or 0)
            min_d         = up.get("min_transaction_date")
            max_d         = up.get("max_transaction_date")
            if isinstance(min_d, datetime) and isinstance(max_d, datetime):
                date_range = f"{min_d.strftime('%d %b %Y')} — {max_d.strftime('%d %b %Y')}"
            else:
                date_range = "—"

            t.setItem(r, 1, _cell(date_str))
            t.setItem(r, 2, _cell(up.get("source_filename") or "Unknown"))
            t.setItem(r, 3, _cell(up.get("sheet_label") or "—", align=Qt.AlignCenter | Qt.AlignVCenter))
            t.setItem(r, 4, _cell(f"{count:,}", align=Qt.AlignCenter | Qt.AlignVCenter))
            t.setItem(r, 5, _cell(
                _fmt_num(closing_bal, "ZMW ", 0),
                align=Qt.AlignRight | Qt.AlignVCenter,
            ))
            t.setItem(r, 6, _cell(date_range))
            self._put_upload_row_chrome(r)
            _finish_table_row(t, r)

            total_balance += closing_bal
            total_recs    += count

        self._totals.set_total("balance", total_balance, "Closing bal: ZMW ")
        self._totals.set_total("count",   total_recs,    "")
        self._sync_bulk_delete_btn()

    def _on_menu(self, pos) -> None:
        row = self._table.rowAt(pos.y())
        if not (0 <= row < len(self._uploads)):
            return
        menu = apply_light_menu(QMenu(self))
        act = menu.addAction("Delete this upload")
        if menu.exec(self._table.viewport().mapToGlobal(pos)) == act:
            self.delete_clicked.emit(self._uploads[row])


class _ZambiaParkingUploadDetail(_UploadDetailChromeMixin, _FeedExportMixin, QWidget):
    _export_title = "Zambia Parking Upload"
    _export_filename = "ZambiaParking_Upload"
    _export_headers = _ZAMBIA_PARK_HEADERS
    _export_row_fn = staticmethod(_zambia_export_row)
    _export_svc = "get_zambia_parking_upload_records"
    _export_kind = "upload"

    back_requested = Signal()
    delete_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._upload_id = ""
        self._upload_doc: dict = {}
        self._search    = ""
        self._loaded    = 0
        self._total     = 0
        self._loading   = False
        self._build()

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)

        self._add_upload_detail_nav(vl)
        self._summary_frame, self._in_lbl, self._out_lbl, self._bal_lbl = (
            self._park_detail_money_kpi("ZMW")
        )
        self._add_upload_detail_filter_row(
            vl,
            placeholder="Search plate, ticket, destination…",
            on_search=self._on_search,
        )

        self._table = _make_table(_ZAMBIA_PARK_HEADERS)
        self._table.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self._sort_state = wire_feed_table_sort(
            self._table, ZAMBIA_PARKING_SORT,
            default_field="transaction_date", default_asc=False,
            on_sort_changed=_feed_sort_reload(self),
        )
        _bind_feed_columns(self._table, "zambia")
        vl.addWidget(self._table, 1)

        self._totals = _TotalsBar([("debit", "ZMW "), ("credit", "CR: ZMW ")])
        vl.addWidget(self._totals)

        self._status_lbl = _lbl("", size=11, color=_TM)
        self._status_lbl.setAlignment(Qt.AlignCenter)
        vl.addWidget(self._status_lbl)

    def load_upload(self, upload_doc: dict) -> None:
        self._upload_doc = upload_doc
        self._upload_id = str(upload_doc.get("_id") or "")
        filename      = upload_doc.get("source_filename") or "Unknown file"
        sheet_label   = upload_doc.get("sheet_label") or "—"
        count         = int(upload_doc.get("record_count", 0))
        total_debit   = float(upload_doc.get("total_debit", 0) or 0)
        total_credit  = float(upload_doc.get("total_credit", 0) or 0)
        import_dt     = upload_doc.get("import_date")
        date_str      = (
            import_dt.strftime("%d %b %Y")
            if isinstance(import_dt, datetime) else ""
        )

        self._crumb_lbl.setText(f"Uploads  ›  {filename}  ›  {sheet_label}")
        self._info_lbl.setText(
            f"{sheet_label}   •   {count:,} rows   •   {date_str}"
        )
        _set_zambia_summary(self._in_lbl, self._out_lbl, self._bal_lbl, total_credit, total_debit)

        self._totals.set_total("debit",  total_debit,  "ZMW ")
        self._totals.set_total("credit", total_credit, "CR: ZMW ")

        self._search = ""
        self._search_edit.blockSignals(True)
        self._search_edit.setText("")
        self._search_edit.blockSignals(False)
        self._reset_and_load()

    def _reset_and_load(self) -> None:
        self._loaded = 0
        self._total = 0
        self._table.setRowCount(0)
        asyncio.ensure_future(self._load_initial())

    def _update_status(self) -> None:
        if self._loading:
            suffix = "  •  Loading…"
        elif self._loaded >= self._total:
            suffix = ""
        else:
            suffix = "  •  Scroll down for more"
        self._status_lbl.setText(
            f"Showing {self._loaded:,} of {self._total:,}{suffix}"
        )

    async def _load_initial(self) -> None:
        from tahmeed.services import accountant_service as svc
        if not self._upload_id or self._loading:
            return
        self._loading = True
        self._begin_feed_loading()
        self._update_status()
        try:
            try:
                recs, total = await asyncio.gather(
                    svc.get_zambia_parking_upload_records(
                        self._upload_id, self._search, _SCROLL_CHUNK, 0,
                        **sort_kw(self._sort_state),
                    ),
                    svc.count_zambia_parking_upload_records(self._upload_id, self._search),
                )
            except Exception:
                self._status_lbl.setText("Failed to load records.")
                return
            self._total = total
            self._append_rows(recs)
            self._loaded = len(recs)
            self._update_status()

        finally:
            self._loading = False
            self._end_feed_loading()

    async def _load_more(self) -> None:
        from tahmeed.services import accountant_service as svc
        if not self._upload_id or self._loading or self._loaded >= self._total:
            return
        self._loading = True
        self._update_status()
        try:
            recs = await svc.get_zambia_parking_upload_records(
                self._upload_id, self._search, _SCROLL_CHUNK, self._loaded,
                **sort_kw(self._sort_state),
            )
        except Exception:
            self._loading = False
            self._update_status()
            return
        if recs:
            self._append_rows(recs)
            self._loaded += len(recs)
        self._loading = False
        self._update_status()

    def _append_rows(self, recs: List[dict]) -> None:
        for rec in recs:
            r = self._table.rowCount()
            self._table.insertRow(r)
            _zambia_fill_row(self._table, r, rec)

    def _on_scroll(self, value: int) -> None:
        bar = self._table.verticalScrollBar()
        if bar.maximum() <= 0:
            return
        if value >= bar.maximum() - 24:
            asyncio.ensure_future(self._load_more())

    def _on_search(self, text: str) -> None:
        self._search = text
        self._reset_and_load()


class ZambiaParkingWidget(_FeedRibbonPageMixin, QWidget):
    """
    Zambia Parking main page.

    Tabs: All Entries, Money In (credit), Uploads (browse + drill-down), Skipped.
    Chrome: title + QB-style ribbon + filters left / tabs right.
    """

    _ribbon_uploads_tab = 2
    _ribbon_filter_tab_indexes = {0, 1}

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # Dashboard shows this shell first, then schedule_call(refresh) so the
        # tab switch is instant — do not load data inside __init__.
        self._build()

    def _build(self) -> None:
        from tahmeed.ui.widgets.feed_ribbon_toolbar import FeedRibbonToolbar

        self.setStyleSheet(f"background:{_BG};")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(16, 12, 16, 12)
        vl.setSpacing(8)

        vl.addWidget(_PageHeader("Zambia Parking", "mdi.map"))

        self._ribbon = FeedRibbonToolbar(
            import_label="Import Latest\nSheet",
            import_tip="Import the latest sheet from a Zambia Parking workbook",
            bulk_import_label="Bulk Import\nAll Sheets",
        )
        self._wire_feed_ribbon()
        vl.addWidget(self._ribbon)

        self._tabs = _SegmentTabBar(
            ["All Entries", "Money In", "Uploads", "Skipped"], stretch=False,
        )
        chrome, self._chrome_filters = _make_feed_chrome_bar(self._tabs)
        vl.addWidget(chrome)

        self._main_stack = QStackedWidget()
        self._main_stack.setStyleSheet("background:transparent;")

        self._all_entries = _ZambiaParkingAllEntries()
        self._main_stack.addWidget(self._all_entries)

        self._money_in = _ZambiaParkingMoneyInEntries()
        self._main_stack.addWidget(self._money_in)

        upload_host = QWidget()
        upload_host.setStyleSheet("background:transparent;")
        upload_vl = QVBoxLayout(upload_host)
        upload_vl.setContentsMargins(0, 0, 0, 0)
        upload_vl.setSpacing(0)

        self._upload_stack = QStackedWidget()
        self._upload_stack.setStyleSheet("background:transparent;")

        self._browse = _ZambiaParkingUploadBrowse()
        self._browse.upload_clicked.connect(self._show_detail)
        self._browse.delete_clicked.connect(self._on_delete_upload)
        self._browse.bulk_delete_clicked.connect(self._on_bulk_delete_uploads)
        self._upload_stack.addWidget(self._browse)

        self._detail = _ZambiaParkingUploadDetail()
        self._detail.back_requested.connect(self._show_browse)
        self._detail.delete_requested.connect(self._on_delete_upload)
        self._upload_stack.addWidget(self._detail)

        upload_vl.addWidget(self._upload_stack, 1)
        self._main_stack.addWidget(upload_host)

        from tahmeed.ui.accountant.skipped_trucks_tab import SkippedTrucksTab
        self._skipped = SkippedTrucksTab("zambia_parking")
        _bind_skipped_segment_badge(
            self._tabs, 3, self._skipped, feed_key="zambia_parking"
        )
        self._main_stack.addWidget(self._skipped)

        self._tabs.tab_changed.connect(self._on_main_tab)
        vl.addWidget(self._main_stack, 1)
        self._sync_chrome_for_tab(0)

    def _on_main_tab(self, idx: int) -> None:
        self._main_stack.setCurrentIndex(idx)
        self._sync_chrome_for_tab(idx)
        if idx == 1:
            self._money_in.refresh()
        elif idx == 2:
            self._show_browse()
        elif idx == 3:
            self._skipped.refresh()

    def refresh(self) -> None:
        # Default pane only — other tabs refresh on first visit via _on_main_tab.
        self._all_entries.refresh()

    def _show_browse(self) -> None:
        self._upload_stack.setCurrentIndex(0)
        self._browse.refresh()
        self._sync_upload_chrome()

    def _show_detail(self, upload_doc: dict) -> None:
        self._tabs.set_index(2, emit=False)
        self._main_stack.setCurrentIndex(2)
        self._upload_stack.setCurrentIndex(1)
        self._detail.load_upload(upload_doc)
        self._sync_upload_chrome()

    def _download_template(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Import Template",
            "Zambia_Parking_Import_Template.xlsx",
            "Excel Files (*.xlsx)",
        )
        if not path:
            return
        try:
            _write_xlsx_template(path, "", _ZAMBIA_PARK_HEADERS)
            QMessageBox.information(
                self, "Template Saved",
                f"Empty template saved to:\n{path}\n\n"
                "Fill in your data using the column headers shown, then import the file.",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Template Error", str(exc))

    def _open_import(self) -> None:
        dlg = ZambiaParkingImportDialog(parent=self)
        dlg.imported.connect(self._on_imported)
        dlg.exec()

    def _on_imported(self, n: int) -> None:
        skipped = int(getattr(self.sender(), "_last_skipped", 0) or 0)
        msg = f"Imported {n:,} rows."
        if skipped:
            msg += f"\n{skipped:,} parked in Skipped for follow-up."
        QMessageBox.information(self, "Import Complete", msg)
        self._all_entries.refresh()
        self._money_in.refresh()
        self._show_browse()
        if skipped:
            self._tabs.set_index(3)
            self._skipped.refresh()
        else:
            self._tabs.set_index(2)

    def _open_bulk_import(self) -> None:
        from tahmeed.services import accountant_service as svc
        dlg = BulkSheetImportDialog(
            title="Bulk Import — Zambia Parking",
            hint=(
                "Every sheet (week) in the workbook is listed. "
                "All new sheets are pre-selected — adjust with Select All New, "
                "Select Last, Clear, or individual checkboxes. "
                "Already uploaded sheets are skipped."
            ),
            parse_all_fn=_parse_zambia_all_sheets,
            existing_fn=svc.zambia_existing_sheet_labels,
            save_fn=svc.save_imported_feed,
            balance_fn=_zambia_batch_balance,
            balance_header="CLOSING BAL (ZMW)",
            feed_key="zambia_parking",
            initial_selection="all",
            parent=self,
        )
        dlg.imported.connect(self._on_bulk_imported)
        dlg.exec()

    def _on_bulk_imported(self, sheets: int, rows: int) -> None:
        skipped = int(getattr(self.sender(), "_last_skipped", 0) or 0)
        msg = (
            f"Imported {sheets:,} sheet{'s' if sheets != 1 else ''} ({rows:,} rows)."
        )
        if skipped:
            msg += f"\n{skipped:,} parked in Skipped for follow-up."
        QMessageBox.information(self, "Bulk Import Complete", msg)
        self._all_entries.refresh()
        self._money_in.refresh()
        self._show_browse()
        if skipped:
            self._tabs.set_index(3)
            self._skipped.refresh()
        else:
            self._tabs.set_index(2)

    def _on_delete_upload(self, upload_doc: dict) -> None:
        upload_id = str(upload_doc.get("_id") or "")
        if not upload_id:
            return
        filename = str(upload_doc.get("source_filename") or "Unknown file")
        sheet_label = upload_doc.get("sheet_label") or "—"
        count = int(upload_doc.get("record_count", 0))
        from tahmeed.ui.accountant.feed_upload_actions import confirm_move_upload_to_trash
        label = f'{filename} / {sheet_label}'
        if not confirm_move_upload_to_trash(self, filename=label, count=count):
            return
        from tahmeed.ui.async_utils import schedule_coro
        schedule_coro(self._delete_upload(upload_id, label))

    async def _delete_upload(self, upload_id: str, filename: str = "") -> None:
        from tahmeed.ui.accountant.feed_upload_actions import soft_delete_upload_with_undo

        def _done() -> None:
            self._all_entries.refresh()
            self._money_in.refresh()
            self._show_browse()

        await soft_delete_upload_with_undo(
            self,
            feed_slug="zambia-parking",
            upload_id=upload_id,
            filename=filename,
            on_done=_done,
        )


    def _on_bulk_delete_uploads(self, docs: list) -> None:
        def _done() -> None:
            self._all_entries.refresh()
            self._money_in.refresh()
            self._show_browse()

        _start_bulk_upload_delete(
            self,
            docs,
            feed_slug="zambia-parking",
            on_done=_done,
        )

# ═══════════════════════════════════════════════════════════════════════════════
#  Placeholder widget factory  (Afritrack, Third Party, COMESA)
# ═══════════════════════════════════════════════════════════════════════════════

class _PlaceholderExpenseWidget(QWidget):
    def __init__(
        self,
        title: str,
        icon_name: str,
        hint: str = "Import functionality coming soon.",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setStyleSheet(f"background:{_BG};")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(20, 20, 20, 16)
        vl.setSpacing(12)

        header = _PageHeader(title, icon_name)
        import_btn = _btn("Import", "mdi.upload-outline")
        import_btn.setEnabled(False)
        header.add_right(import_btn)
        vl.addWidget(header)
        vl.addWidget(_hsep())

        # Coming Soon card
        card = QFrame()
        card.setStyleSheet(
            f"QFrame{{background:{_WHITE};border:1px solid {_BORDER};"
            "border-radius:8px;}"
        )
        card_vl = QVBoxLayout(card)
        card_vl.setContentsMargins(0, 60, 0, 60)
        card_vl.setAlignment(Qt.AlignCenter)

        try:
            icon_lbl = QLabel()
            icon_lbl.setPixmap(qta.icon(icon_name, color="#D1D5DB").pixmap(56, 56))
            icon_lbl.setAlignment(Qt.AlignCenter)
            icon_lbl.setStyleSheet("background:transparent;border:none;")
            card_vl.addWidget(icon_lbl)
        except Exception:
            pass

        card_vl.addSpacing(16)
        t_lbl = _lbl("Coming Soon", size=16, weight=700, color=_TM)
        t_lbl.setAlignment(Qt.AlignCenter)
        card_vl.addWidget(t_lbl)

        card_vl.addSpacing(6)
        h_lbl = _lbl(hint, size=12, color=_T2)
        h_lbl.setAlignment(Qt.AlignCenter)
        card_vl.addWidget(h_lbl)

        vl.addWidget(card, 1)

    def refresh(self) -> None:
        pass


# ═══════════════════════════════════════════════════════════════════════════════
#  Afritrack — Schedule of Differences  (Excel-style interactive grid)
# ═══════════════════════════════════════════════════════════════════════════════

_AF_HEADERS = [
    "S/NO", "TRUCKS", "NO OF DAYS", "NON-TRANS DAYS",
    "TRANS DAYS", "RATE / DAY", "TOTAL (TAHMEED)",
    "TOTAL (INVOICE)", "VARIANCE", "REMARKS",
]
_AF_NCOLS       = len(_AF_HEADERS)
_AF_COL_SNO     = 0
_AF_COL_TRUCK   = 1
_AF_COL_DAYS    = 2
_AF_COL_NTRANS  = 3
_AF_COL_TRANS   = 4   # formula: DAYS − NTRANS
_AF_COL_RATE    = 5
_AF_COL_TOTAL_T = 6   # formula: TRANS × RATE
_AF_COL_TOTAL_I = 7
_AF_COL_VAR     = 8   # formula: TOTAL_T − TOTAL_I
_AF_COL_REMARKS = 9
_AF_FORMULA_COLS = frozenset({_AF_COL_TRANS, _AF_COL_TOTAL_T, _AF_COL_VAR})
_AF_NUM_COLS     = frozenset(range(2, 9))    # cols 2-8 are numeric

_AF_FOOTER_DEFS: List[Tuple[str, bool, bool, bool, bool]] = [
    # (key,        bold,   red,    show_i, show_var)
    ("sub",        False,  False,  True,   True),
    ("inst",       False,  False,  True,   True),
    ("sub2",       False,  False,  True,   True),
    ("vat",        False,  False,  True,   True),
    ("sub3",       False,  False,  True,   True),
    ("wht",        False,  False,  True,   True),
    ("payable",    True,   False,  True,   True),
    ("bal",        False,  True,   False,  False),
    ("total",      True,   True,   False,  False),
]


# ── tiny helpers ───────────────────────────────────────────────────────────────

def _af_flt(text: str) -> float:
    if not text or text in ("-", "—"):
        return 0.0
    try:
        return float(text.replace(",", ""))
    except Exception:
        return 0.0


def _af_fmt(val: float, decimals: int = 2) -> str:
    if val == 0.0:
        return "-"
    return f"{val:,.{decimals}f}"


class _AfritrackParsed(NamedTuple):
    rows: List[List[str]]
    inst_t: float = 0.0
    inst_i: float = 0.0
    bal_mar: float = 0.0
    vat_rate: float = 18.0
    inst_label: str = "Installation Fees"
    total_label: str = ""
    statement_tahmeed: float = 0.0
    statement_invoice: float = 0.0


def _afritrack_compute_footer(
    sum_t: float,
    sum_i: float,
    inst_t: float = 0.0,
    inst_i: float = 0.0,
    bal_mar: float = 0.0,
    vat_rate: float = 18.0,
) -> Dict[str, Tuple[float, Optional[float], Optional[float]]]:
    """Excel footer math: VAT on subtotal+fees; WHT 5% on the pre-VAT subtotal."""
    s2t = sum_t + inst_t
    s2i = sum_i + inst_i
    rate = vat_rate if vat_rate > 0 else 18.0
    vat_t = s2t * rate / 100.0
    vat_i = s2i * rate / 100.0
    s3t = s2t + vat_t
    s3i = s2i + vat_i
    wt = s2t * 0.05
    wi = s2i * 0.05
    pt = s3t - wt
    pi = s3i - wi
    return {
        "sub":     (sum_t, sum_i, sum_t - sum_i),
        "inst":    (inst_t, inst_i, inst_t - inst_i),
        "sub2":    (s2t, s2i, s2t - s2i),
        "vat":     (vat_t, vat_i, vat_t - vat_i),
        "sub3":    (s3t, s3i, s3t - s3i),
        "wht":     (wt, wi, wt - wi),
        "payable": (pt, pi, pt - pi),
        "bal":     (bal_mar, None, None),
        "total":   (pt + bal_mar, None, None),
    }


def _af_first_label(row) -> str:
    for cell in row[:9]:
        text = str(cell or "").strip()
        if text:
            return text
    return ""


# ── Excel-style reader ─────────────────────────────────────────────────────────

def _read_afritrack_file(path: str) -> _AfritrackParsed:
    """Parse Afritrack xlsx truck rows plus statement footer figures."""
    if not _HAS_OPENPYXL:
        raise RuntimeError("openpyxl is required to import Afritrack files.")
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb.active
    raw = list(ws.iter_rows(values_only=True))
    if not raw:
        return _AfritrackParsed(rows=[])

    data_rows: List[List[str]] = []
    inst_t = inst_i = bal_mar = 0.0
    vat_rate = 18.0
    inst_label = "Installation Fees"
    total_label = ""
    last_sub_t = 0.0
    statement_t = statement_i = 0.0
    saw_truck_sub = False

    def _v(row, idx, fallback=0.0):
        try:
            v = row[idx] if len(row) > idx else None
            return float(v) if v is not None else fallback
        except Exception:
            return fallback

    def _s(val, dec=2):
        if val is None or val == 0.0:
            return "-"
        try:
            f = float(val)
            return f"{f:,.{dec}f}" if f != 0 else "-"
        except Exception:
            return str(val).strip()

    for row in raw[1:]:           # skip header row
        sno = row[0] if row else None
        if sno is None:
            label = " ".join(str(c or "").lower() for c in row[:9])
            if "installation fee" in label:
                inst_t = _v(row, 6)
                inst_i = _v(row, 7)
                inst_label = _af_first_label(row) or inst_label
            elif "bal mar" in label or "balance mar" in label:
                bal_mar = _v(row, 6)
            elif "total payable" in label:
                total_label = _af_first_label(row)
            elif "vat" in label and "wht" not in label:
                vat_t = _v(row, 6)
                if last_sub_t:
                    raw_rate = vat_t / last_sub_t * 100.0
                    vat_rate = (
                        float(round(raw_rate))
                        if abs(raw_rate - round(raw_rate)) < 0.08
                        else round(raw_rate, 2)
                    )
            else:
                maybe_sub = _v(row, 6)
                if maybe_sub:
                    last_sub_t = maybe_sub
                    if not saw_truck_sub:
                        statement_t = maybe_sub
                        statement_i = _v(row, 7)
                        saw_truck_sub = True
            continue
        try:
            sno = int(sno)
        except (TypeError, ValueError):
            continue

        days    = _v(row, 2)
        ntrans  = _v(row, 3)
        trans   = _v(row, 4) if (len(row) > 4 and row[4] is not None) else days - ntrans
        rate    = _v(row, 5)
        total_t = _v(row, 6) if (len(row) > 6 and row[6] is not None) else trans * rate
        total_i = _v(row, 7)
        if len(row) > 8 and row[8] is not None:
            variance = _v(row, 8)
        else:
            variance = total_t - total_i
        remarks = str(row[9] or "").strip() if len(row) > 9 else ""

        def _int_or_dec(f):
            return _s(f, 0) if f == int(f) else _s(f)

        data_rows.append([
            str(sno),
            str(row[1] or "").strip(),
            _int_or_dec(days),
            _int_or_dec(ntrans),
            _int_or_dec(trans),
            _s(rate, 6),
            _s(total_t),
            _s(total_i),
            _s(variance),
            remarks,
        ])

    if not saw_truck_sub:
        statement_t = sum(_af_flt(r[_AF_COL_TOTAL_T]) if len(r) > _AF_COL_TOTAL_T else 0.0 for r in data_rows)
        statement_i = sum(_af_flt(r[_AF_COL_TOTAL_I]) if len(r) > _AF_COL_TOTAL_I else 0.0 for r in data_rows)

    return _AfritrackParsed(
        rows=data_rows,
        inst_t=inst_t,
        inst_i=inst_i,
        bal_mar=bal_mar,
        vat_rate=vat_rate,
        inst_label=inst_label,
        total_label=total_label,
        statement_tahmeed=statement_t,
        statement_invoice=statement_i,
    )


# ── Excel exporter ─────────────────────────────────────────────────────────────

def _export_afritrack_xlsx(
    path: str,
    grid: "_AfritrackGrid",
    inst_t: float,
    inst_i: float,
    bal_mar: float,
    vat_rate: float,
    period: str,
) -> None:
    if not _HAS_OPENPYXL:
        raise RuntimeError("openpyxl is required for Excel export.")
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = f"Afritrack {period}"

    thin  = Side(border_style="thin", color="E5E7EB")
    bdr   = Border(left=thin, right=thin, top=thin, bottom=thin)
    r_aln = Alignment(horizontal="right",  vertical="center")
    l_aln = Alignment(horizontal="left",   vertical="center")
    c_aln = Alignment(horizontal="center", vertical="center")
    w_aln = Alignment(horizontal="center", vertical="center", wrap_text=True)

    hdr_fill = PatternFill("solid", fgColor="EFF6FF")
    hdr_font = Font(name="Calibri", bold=True, size=11, color="1E3A5F")
    frm_fill = PatternFill("solid", fgColor="EFF6FF")
    frm_font = Font(name="Calibri", size=11, color="1D4ED8")
    alt_fill = PatternFill("solid", fgColor="F9FAFB")
    red_fill = PatternFill("solid", fgColor="FEF2F2")
    red_font = Font(name="Calibri", bold=True, size=11, color="B91C1C")
    bld_font = Font(name="Calibri", bold=True, size=11)
    nrm_font = Font(name="Calibri", size=11)

    col_widths_ch = [6, 16, 10, 12, 10, 10, 15, 15, 10, 20]
    for c, w in enumerate(col_widths_ch, 1):
        ws.column_dimensions[get_column_letter(c)].width = w

    # header row
    ws.row_dimensions[1].height = 34
    col_labels = [
        "S/NO", "TRUCKS", f"NO OF DAYS\n{period.upper()}",
        "NON-TRANS\nDAYS", "TRANS\nDAYS", "RATE/DAY",
        "TOTAL AS PER\nTAHMEED", "TOTAL AS PER\nINVOICE", "VARIANCE", "REMARKS",
    ]
    for c, label in enumerate(col_labels, 1):
        cell = ws.cell(row=1, column=c, value=label)
        cell.font = hdr_font; cell.fill = hdr_fill
        cell.border = bdr;   cell.alignment = w_aln

    # data rows
    data = grid.get_all_data()
    for ri, row in enumerate(data, 2):
        ws.row_dimensions[ri].height = 18
        is_alt = (ri % 2 == 0)
        for ci, val in enumerate(row, 1):
            is_formula = (ci - 1) in _AF_FORMULA_COLS
            num = None
            if 3 <= ci <= 9 and val not in ("", "-", "—"):
                try:
                    num = float(val.replace(",", ""))
                except Exception:
                    pass
            cell = ws.cell(row=ri, column=ci,
                           value=num if num is not None else (val or None))
            cell.border    = bdr
            cell.alignment = r_aln if 3 <= ci <= 9 else (c_aln if ci == 1 else l_aln)
            if is_formula:
                cell.font = frm_font; cell.fill = frm_fill
            elif is_alt:
                cell.font = nrm_font; cell.fill = alt_fill
            else:
                cell.font = nrm_font

    # footer rows
    st_t, st_i, _ = grid.get_col_totals()
    fig = _afritrack_compute_footer(st_t, st_i, inst_t, inst_i, bal_mar, vat_rate)
    vr = vat_rate if vat_rate > 0 else 18.0

    fr = len(data) + 2
    footer_rows = [
        (fr,   "",                                    *fig["sub"],     False, False),
        (fr+1, "Installation Fees",                   *fig["inst"],    False, False),
        (fr+2, "",                                    *fig["sub2"],    False, False),
        (fr+3, f"VAT @ {vr:.0f}%",                    *fig["vat"],     False, False),
        (fr+4, "",                                    *fig["sub3"],    False, False),
        (fr+5, "Less WHT @ 5%",                       *fig["wht"],     False, False),
        (fr+6, "Amount Payable",                      *fig["payable"], True,  False),
        (fr+7, "Add Bal. Mar (WHT Calculations)",     *fig["bal"],     False, True),
        (fr+8, f"Total Payable {period} Account",     *fig["total"],   True,  True),
    ]
    for frow, label, vt_, vi_, vvar, bold, red in footer_rows:
        ws.row_dimensions[frow].height = 18
        if label:
            lc = ws.cell(row=frow, column=5, value=label)
            lc.alignment = r_aln
            lc.font = red_font if red else (bld_font if bold else nrm_font)
            if red:
                lc.fill = red_fill
        for xc, xv in [(_AF_COL_TOTAL_T+1, vt_),
                        (_AF_COL_TOTAL_I+1, vi_),
                        (_AF_COL_VAR+1,     vvar)]:
            if xv is not None:
                cell = ws.cell(row=frow, column=xc, value=xv)
                cell.alignment = r_aln; cell.border = bdr
                cell.font = red_font if red else (bld_font if bold else nrm_font)
                if red:
                    cell.fill = red_fill

    wb.save(path)


# ── Editable grid ─────────────────────────────────────────────────────────────

class _AfritrackGrid(QTableWidget):
    """
    Editable Excel-like grid.  Formula cols (TRANS DAYS, TOTAL TAHMEED,
    VARIANCE) auto-compute and are read-only.  All other cols are editable.
    Supports Ctrl+C/X/V, Ctrl+Z/Y, Delete, multi-select, right-click menu.
    """
    data_changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(0, _AF_NCOLS, parent)
        self._block          = False
        self._undo_stack: List[List[List[str]]] = []
        self._redo_stack: List[List[List[str]]] = []
        self._pre_edit_snap: Optional[List[List[str]]] = None
        self._setup()

    # ── initialisation ────────────────────────────────────────────────────────

    def _setup(self) -> None:
        self.setHorizontalHeaderLabels(_AF_HEADERS)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setEditTriggers(
            QAbstractItemView.DoubleClicked | QAbstractItemView.AnyKeyPressed
        )
        self.setAlternatingRowColors(False)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setMinimumSectionSize(18)
        self.verticalHeader().setDefaultSectionSize(_ROW_H)
        self.setShowGrid(True)
        self.setSortingEnabled(False)

        hdr = self.horizontalHeader()
        hdr.setHighlightSections(False)
        hdr.setMinimumSectionSize(36)
        hdr.setStretchLastSection(True)
        col_widths = [38, 110, 60, 76, 60, 62, 96, 96, 66, 120]
        for c, w in enumerate(col_widths):
            self.setColumnWidth(c, w)

        self.setStyleSheet(self._grid_ss())
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._ctx_menu)
        self.currentItemChanged.connect(self._capture_pre_edit)
        self.itemChanged.connect(self._on_item_changed)

    def _grid_ss(self) -> str:
        return (
            f"QTableWidget{{background:{_WHITE};gridline-color:{_BORDER};"
            "border:none;font-size:12px;font-family:'Segoe UI';}"
            f"QTableWidget::item{{padding:0 6px;color:{_T1};}}"
            f"QTableWidget::item:selected{{background:{_QB_SEL_BG};color:{_QB_SEL_FG};}}"
            f"QHeaderView::section{{background:{_QB_HDR_BG};color:{_QB_HDR_FG};"
            "font-size:10px;font-weight:700;font-family:'Segoe UI';"
            f"border:none;border-right:1px solid {_BORDER};"
            f"border-bottom:2px solid {_BLUE};padding:0 6px;height:{_HDR_H}px;}}"
            "QScrollBar:vertical{width:8px;background:transparent;}"
            f"QScrollBar::handle:vertical{{background:#D1D5DB;border-radius:4px;}}"
            "QScrollBar:horizontal{height:8px;background:transparent;}"
            f"QScrollBar::handle:horizontal{{background:#D1D5DB;border-radius:4px;}}"
        )

    # ── keyboard ──────────────────────────────────────────────────────────────

    def keyPressEvent(self, event) -> None:
        mod = event.modifiers()
        key = event.key()
        if mod == Qt.ControlModifier:
            if key == Qt.Key_C: self._do_copy();  return
            if key == Qt.Key_X: self._do_cut();   return
            if key == Qt.Key_V: self._do_paste();  return
            if key == Qt.Key_Z: self._do_undo();   return
            if key == Qt.Key_Y: self._do_redo();   return
        # Tab on last column → wrap to TRUCKS col of next row (add row if needed)
        if key == Qt.Key_Tab and not (mod & Qt.ShiftModifier):
            row, col = self.currentRow(), self.currentColumn()
            if col == _AF_NCOLS - 1:
                if row >= self.rowCount() - 1:
                    self.add_row()
                self.setCurrentCell(min(row + 1, self.rowCount() - 1), _AF_COL_TRUCK)
                return
        if key == Qt.Key_Delete:
            self.delete_selected_rows(); return
        if key == Qt.Key_Backspace:
            self._do_clear(); return
        super().keyPressEvent(event)

    def closeEditor(self, editor, hint) -> None:
        """Tab while editing the last column → commit + move to TRUCKS of next row."""
        from PySide6.QtWidgets import QAbstractItemDelegate
        if hint == QAbstractItemDelegate.EditNextItem:
            col = self.currentColumn()
            row = self.currentRow()
            if col == _AF_NCOLS - 1:
                super().closeEditor(editor, QAbstractItemDelegate.SubmitModelCache)
                if row >= self.rowCount() - 1:
                    self.add_row()
                self.setCurrentCell(min(row + 1, self.rowCount() - 1), _AF_COL_TRUCK)
                return
        super().closeEditor(editor, hint)

    # ── copy / cut / paste ────────────────────────────────────────────────────

    def _sel_rows_cols(self) -> Tuple[List[int], List[int]]:
        idxs = self.selectedIndexes()
        if not idxs:
            return [], []
        return (
            sorted({i.row() for i in idxs}),
            sorted({i.column() for i in idxs}),
        )

    def _do_copy(self) -> None:
        rows, cols = self._sel_rows_cols()
        if not rows:
            return
        lines = []
        for r in rows:
            lines.append("\t".join(
                (self.item(r, c).text() if self.item(r, c) else "") for c in cols
            ))
        QApplication.clipboard().setText("\n".join(lines))

    def _do_cut(self) -> None:
        self._do_copy()
        self._do_clear()

    def _do_paste(self) -> None:
        text = QApplication.clipboard().text()
        if not text:
            return
        paste_rows = [line.split("\t") for line in text.splitlines()]
        while paste_rows and all(c == "" for c in paste_rows[-1]):
            paste_rows.pop()
        sel_rows, sel_cols = self._sel_rows_cols()
        r0 = sel_rows[0] if sel_rows else max(self.currentRow(), 0)
        c0 = sel_cols[0] if sel_cols else max(self.currentColumn(), 0)
        self._push_undo()
        self._block = True
        for dr, row_data in enumerate(paste_rows):
            r = r0 + dr
            if r >= self.rowCount():
                self._insert_blank_row(r)
            for dc, val in enumerate(row_data):
                c = c0 + dc
                if c >= self.columnCount() or c in _AF_FORMULA_COLS:
                    continue
                item = self.item(r, c) or QTableWidgetItem()
                item.setText(val.strip())
                self._style_item(item, r, c)
                self.setItem(r, c, item)
        self._block = False
        self._recalc_all()
        self.data_changed.emit()

    def _do_clear(self) -> None:
        self._push_undo()
        self._block = True
        for item in self.selectedItems():
            if item.column() not in (_AF_FORMULA_COLS | {_AF_COL_SNO}):
                item.setText("")
        self._block = False
        self._recalc_all()
        self.data_changed.emit()

    # ── undo / redo ───────────────────────────────────────────────────────────

    def _snapshot(self) -> List[List[str]]:
        return [
            [(self.item(r, c).text() if self.item(r, c) else "")
             for c in range(self.columnCount())]
            for r in range(self.rowCount())
        ]

    def _push_undo(self) -> None:
        self._undo_stack.append(self._snapshot())
        if len(self._undo_stack) > 50:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    def _restore(self, snap: List[List[str]]) -> None:
        self._block = True
        self.setRowCount(len(snap))
        for r, row_data in enumerate(snap):
            for c, text in enumerate(row_data):
                item = self.item(r, c) or QTableWidgetItem()
                item.setText(text)
                self._style_item(item, r, c)
                self.setItem(r, c, item)
        self._block = False
        self._recalc_all()
        self.data_changed.emit()

    def _do_undo(self) -> None:
        if not self._undo_stack:
            return
        self._redo_stack.append(self._snapshot())
        self._restore(self._undo_stack.pop())

    def _do_redo(self) -> None:
        if not self._redo_stack:
            return
        self._push_undo()
        self._restore(self._redo_stack.pop())

    # ── formula engine ────────────────────────────────────────────────────────

    def _capture_pre_edit(self, _curr, _prev) -> None:
        if not self._block:
            self._pre_edit_snap = self._snapshot()

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._block:
            return
        col = item.column()
        if col not in _AF_FORMULA_COLS:
            if self._pre_edit_snap is not None:
                self._undo_stack.append(self._pre_edit_snap)
                if len(self._undo_stack) > 50:
                    self._undo_stack.pop(0)
                self._redo_stack.clear()
                self._pre_edit_snap = None
        self._recalc_row(item.row())
        self.data_changed.emit()

    def _recalc_all(self) -> None:
        for r in range(self.rowCount()):
            self._recalc_row(r, renumber=False)
        self._renumber()

    def _recalc_row(self, row: int, renumber: bool = True) -> None:
        self._block = True

        def _txt(c):
            it = self.item(row, c)
            return it.text() if it else ""

        days    = _af_flt(_txt(_AF_COL_DAYS))
        ntrans  = _af_flt(_txt(_AF_COL_NTRANS))
        rate    = _af_flt(_txt(_AF_COL_RATE))
        total_i = _af_flt(_txt(_AF_COL_TOTAL_I))
        trans   = days - ntrans
        total_t = trans * rate
        var     = total_t - total_i

        self._set_fcell(row, _AF_COL_TRANS,   trans,  is_var=False)
        self._set_fcell(row, _AF_COL_TOTAL_T, total_t, is_var=False)
        self._set_fcell(row, _AF_COL_VAR,     var,    is_var=True)

        self._block = False
        if renumber:
            self._renumber()

    def _set_fcell(self, row: int, col: int, val: float,
                   is_var: bool = False) -> None:
        item = self.item(row, col)
        if item is None:
            item = QTableWidgetItem()
            self.setItem(row, col, item)
        item.setText(_af_fmt(val))
        item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        item.setFlags(
            (item.flags() & ~Qt.ItemIsEditable) | Qt.ItemIsSelectable | Qt.ItemIsEnabled
        )
        if is_var:
            if val < -0.005:
                item.setForeground(QColor(_QB_VNEG_FG))
                item.setBackground(QColor(_QB_VNEG_BG))
            elif val > 0.005:
                item.setForeground(QColor(_QB_VPOS_FG))
                item.setBackground(QColor(_QB_FORM_BG))
            else:
                item.setForeground(QColor(_QB_VZRO_FG))
                item.setBackground(QColor(_QB_FORM_BG))
        else:
            item.setForeground(QColor(_QB_FORM_FG))
            item.setBackground(QColor(_QB_FORM_BG))

    def _style_item(self, item: QTableWidgetItem, row: int, col: int) -> None:
        if col in _AF_FORMULA_COLS:
            item.setBackground(QColor(_QB_FORM_BG))
            item.setForeground(QColor(_QB_FORM_FG))
            item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        elif col in _AF_NUM_COLS:
            item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            item.setBackground(QColor(_stripe_bg(row)))
        elif col == _AF_COL_SNO:
            item.setTextAlignment(Qt.AlignCenter | Qt.AlignVCenter)
            item.setForeground(QColor(_T2))
            item.setBackground(QColor(_stripe_bg(row)))
        else:
            item.setBackground(QColor(_stripe_bg(row)))

    def _renumber(self) -> None:
        self._block = True
        for r in range(self.rowCount()):
            item = self.item(r, _AF_COL_SNO)
            if item is None:
                item = QTableWidgetItem()
                self.setItem(r, _AF_COL_SNO, item)
            item.setText(str(r + 1))
            item.setForeground(QColor(_T2))
            item.setTextAlignment(Qt.AlignCenter | Qt.AlignVCenter)
            item.setFlags(
                (item.flags() & ~Qt.ItemIsEditable) | Qt.ItemIsSelectable | Qt.ItemIsEnabled
            )
        self._block = False

    # ── row operations ────────────────────────────────────────────────────────

    def _insert_blank_row(self, r: int) -> None:
        self.insertRow(r)
        self._block = True
        for c in range(_AF_NCOLS):
            item = QTableWidgetItem("")
            self._style_item(item, r, c)
            self.setItem(r, c, item)
        self.setRowHeight(r, _ROW_H)
        self._block = False

    def add_row(self, values: List[str] = None) -> None:
        r = self.rowCount()
        self._insert_blank_row(r)
        if values:
            self._block = True
            for c in range(min(len(values), _AF_NCOLS)):
                if c in (_AF_FORMULA_COLS | {_AF_COL_SNO}):
                    continue
                item = self.item(r, c) or QTableWidgetItem()
                item.setText(str(values[c]) if values[c] is not None else "")
                self._style_item(item, r, c)
                self.setItem(r, c, item)
            self._block = False
        self._recalc_row(r)
        self.scrollToBottom()

    def insert_row_above(self) -> None:
        sel_rows, _ = self._sel_rows_cols()
        r = sel_rows[0] if sel_rows else self.rowCount()
        self._push_undo()
        self._insert_blank_row(r)
        self._recalc_row(r)
        self._renumber()
        self.data_changed.emit()

    def delete_selected_rows(self) -> None:
        rows = sorted({i.row() for i in self.selectedIndexes()}, reverse=True)
        if not rows:
            return
        self._push_undo()
        for r in rows:
            self.removeRow(r)
        self._renumber()
        self.data_changed.emit()

    # ── data access ───────────────────────────────────────────────────────────

    def get_all_data(self) -> List[List[str]]:
        return [
            [(self.item(r, c).text() if self.item(r, c) else "")
             for c in range(self.columnCount())]
            for r in range(self.rowCount())
        ]

    def get_col_totals(self) -> Tuple[float, float, float]:
        def _sum(col):
            return sum(
                _af_flt(self.item(r, col).text() if self.item(r, col) else "")
                for r in range(self.rowCount())
                if not self.isRowHidden(r)
            )
        t = _sum(_AF_COL_TOTAL_T)
        i = _sum(_AF_COL_TOTAL_I)
        return t, i, t - i

    def filter_rows(self, text: str) -> None:
        text = text.lower().strip()
        for r in range(self.rowCount()):
            match = any(
                text in (self.item(r, c).text().lower() if self.item(r, c) else "")
                for c in range(self.columnCount())
            )
            self.setRowHidden(r, bool(text) and not match)

    # ── context menu ──────────────────────────────────────────────────────────

    def _ctx_menu(self, pos) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(
            f"QMenu{{background:{_WHITE};border:1px solid {_BORDER};"
            f"border-radius:6px;padding:4px;"
            f"font-size:12px;font-family:'Segoe UI';}}"
            f"QMenu::item{{padding:6px 20px;border-radius:4px;color:{_T1};}}"
            f"QMenu::item:selected{{background:{_BLUE_L};}}"
            f"QMenu::separator{{height:1px;background:{_BORDER};margin:4px 8px;}}"
        )
        menu.addAction("Copy\t\tCtrl+C",        self._do_copy)
        menu.addAction("Cut\t\tCtrl+X",         self._do_cut)
        menu.addAction("Paste\t\tCtrl+V",        self._do_paste)
        menu.addAction("Clear Cells\tBackspace",  self._do_clear)
        menu.addSeparator()
        menu.addAction("Insert Row Above",              self.insert_row_above)
        menu.addAction("Add Row at Bottom\tTab",        self.add_row)
        menu.addAction("Delete Row(s)\t\tDel",          self.delete_selected_rows)
        menu.addSeparator()
        menu.addAction("Undo\t\tCtrl+Z",  self._do_undo)
        menu.addAction("Redo\t\tCtrl+Y",  self._do_redo)
        menu.exec(self.viewport().mapToGlobal(pos))


# ── Pinned footer ─────────────────────────────────────────────────────────────

class _AfritrackFooter(QWidget):
    """
    Non-scrolling totals section that mirrors the Excel footer layout:
    Subtotal → Installation Fees → Sub2 → VAT → Total+VAT →
    Less WHT @5% → Amount Payable → Add Bal. Mar → Total Payable Account
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._inst_t   = 0.0
        self._inst_i   = 0.0
        self._bal_mar  = 0.0
        self._vat_rate = 18.0
        self._inst_label = "Installation Fees"
        self._total_label = ""
        self._build()

    def _build(self) -> None:
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(0)

        sep = QFrame()
        sep.setFixedHeight(2)
        sep.setStyleSheet(f"background:{_BLUE};border:none;")
        vl.addWidget(sep)

        cap = _lbl("Statement digest  ·  Installation, VAT, WHT, Amount Payable", size=11, weight=600, color=_T2)
        cap.setContentsMargins(8, 6, 8, 4)
        self._cap = cap
        vl.addWidget(cap)

        self._table = QTableWidget(len(_AF_FOOTER_DEFS), _AF_NCOLS)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.horizontalHeader().setVisible(False)
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(_ROW_H)
        self._table.setShowGrid(True)
        self._table.setStyleSheet(self._foot_ss())
        self._table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._table.setFocusPolicy(Qt.NoFocus)

        for ri in range(len(_AF_FOOTER_DEFS)):
            self._table.setSpan(ri, 0, 1, 6)   # cols 0-5 → merged label cell

        self._fix_height()
        vl.addWidget(self._table)

    def _foot_ss(self) -> str:
        return (
            f"QTableWidget{{background:{_QB_FOOT_BG};gridline-color:{_BORDER};"
            "border:none;font-size:12px;font-family:'Segoe UI';}"
            f"QTableWidget::item{{padding:0 8px;color:{_T1};}}"
        )

    def _fix_height(self) -> None:
        n = len(_AF_FOOTER_DEFS)
        default_h = max(24, int(self._table.verticalHeader().defaultSectionSize() or 24))
        total = 2
        for r in range(n):
            h = int(self._table.rowHeight(r) or 0)
            total += h if h > 0 else default_h
        self._table.setFixedHeight(total)
        self.setMinimumHeight(total + 28)

    def sync_columns(self, table: QTableWidget) -> None:
        for c in range(_AF_NCOLS):
            self._table.setColumnWidth(c, table.columnWidth(c))

    def set_params(
        self,
        inst_t: float,
        inst_i: float,
        bal_mar: float,
        vat_rate: float,
        inst_label: str = "Installation Fees",
        total_label: str = "",
    ) -> None:
        self._inst_t = inst_t
        self._inst_i = inst_i
        self._bal_mar = bal_mar
        self._vat_rate = vat_rate if vat_rate > 0 else 18.0
        self._inst_label = inst_label or "Installation Fees"
        self._total_label = total_label or ""

    def refresh(self, sum_t: float, sum_i: float, month: str) -> None:
        fig = _afritrack_compute_footer(
            sum_t, sum_i, self._inst_t, self._inst_i, self._bal_mar, self._vat_rate,
        )
        inst_label = self._inst_label or "Installation Fees"
        total_label = self._total_label or f"Total Payable {month} Account"
        labels = {
            "sub":     "",
            "inst":    inst_label,
            "sub2":    "",
            "vat":     f"VAT @ {self._vat_rate:.0f}%",
            "sub3":    "",
            "wht":     "Less WHT @ 5%",
            "payable": "Amount Payable",
            "bal":     "Add Bal. Mar (WHT Calculations)",
            "total":   total_label,
        }

        t = self._table
        for ri, (key, bold, red, show_i, show_var) in enumerate(_AF_FOOTER_DEFS):
            vt_, vi_, vvar = fig[key]
            label = labels[key]

            # label cell (merged cols 0-5)
            lbl = t.item(ri, 0) or QTableWidgetItem()
            lbl.setText(label)
            lbl.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            fn = lbl.font(); fn.setBold(bold); lbl.setFont(fn)
            if red:
                lbl.setForeground(QColor(_QB_RED_DARK))
                lbl.setBackground(QColor(_QB_RED_BG))
            elif bold:
                lbl.setForeground(QColor(_QB_BOLD_FG))
                lbl.setBackground(QColor(_QB_FOOT_BG))
            else:
                lbl.setForeground(QColor(_T2))
                lbl.setBackground(QColor(_QB_FOOT_BG))
            t.setItem(ri, 0, lbl)

            def _put(col: int, val: Optional[float]) -> None:
                cell = t.item(ri, col) or QTableWidgetItem()
                if val is None:
                    cell.setText(""); cell.setBackground(QColor(_QB_FOOT_BG))
                    t.setItem(ri, col, cell); return
                cell.setText(_af_fmt(val))
                cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                fn2 = cell.font(); fn2.setBold(bold); cell.setFont(fn2)
                if red:
                    cell.setForeground(QColor(_QB_RED_DARK))
                    cell.setBackground(QColor(_QB_RED_BG))
                elif col == _AF_COL_VAR and val < -0.005:
                    cell.setForeground(QColor(_QB_VNEG_FG))
                    cell.setBackground(QColor(_QB_VNEG_BG))
                elif col == _AF_COL_VAR and val > 0.005:
                    cell.setForeground(QColor(_QB_VPOS_FG))
                    cell.setBackground(QColor(_QB_FOOT_BG))
                else:
                    cell.setForeground(QColor(_QB_BOLD_FG if bold else _T1))
                    cell.setBackground(QColor(_QB_FOOT_BG))
                t.setItem(ri, col, cell)

            _put(_AF_COL_TOTAL_T, vt_)
            _put(_AF_COL_TOTAL_I, vi_  if show_i   else None)
            _put(_AF_COL_VAR,     vvar if show_var  else None)

        self._fix_height()

    def get_export_data(self) -> Dict[str, float]:
        return {
            "inst_t":   self._inst_t,
            "inst_i":   self._inst_i,
            "bal_mar":  self._bal_mar,
            "vat_rate": self._vat_rate,
        }


def _af_num(val, default: float = 0.0) -> float:
    try:
        if val is None:
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


def _apply_afritrack_statement_footer(footer: "_AfritrackFooter", doc: dict) -> None:
    """Fill the Excel digest from one upload batch (file footer, not skipped-row sums)."""
    vat = _af_num(doc.get("vat_rate")) or 18.0
    footer.set_params(
        _af_num(doc.get("installation_tahmeed")),
        _af_num(doc.get("installation_invoice")),
        _af_num(doc.get("balance_mar")),
        vat,
        str(doc.get("installation_label") or "Installation Fees"),
        str(doc.get("total_payable_label") or ""),
    )
    sum_t = _af_num(doc.get("statement_tahmeed")) or _af_num(doc.get("total_tahmeed"))
    sum_i = _af_num(doc.get("statement_invoice")) or _af_num(doc.get("total_invoice"))
    footer.refresh(sum_t, sum_i, str(doc.get("period") or ""))
    fname = str(doc.get("source_filename") or doc.get("period") or "").strip()
    if fname and hasattr(footer, "_cap"):
        footer._cap.setText(f"Statement digest  ·  {fname}")


# ── QB Bill-card field helpers ────────────────────────────────────────────────

def _qb_field_widget(label_text: str, input_widget: QWidget) -> QWidget:
    """Small ALL-CAPS gray label above an input — matches QB Bill field style."""
    w = QWidget()
    w.setStyleSheet("background:transparent;")
    vl = QVBoxLayout(w)
    vl.setContentsMargins(0, 0, 0, 0)
    vl.setSpacing(3)
    lbl = QLabel(label_text)
    lbl.setStyleSheet(
        f"color:{_T2};font-size:9px;font-weight:600;letter-spacing:0.8px;"
        f"font-family:'Segoe UI';background:transparent;"
    )
    vl.addWidget(lbl)
    vl.addWidget(input_widget)
    return w


def _qb_amount_widget(
    label_text: str,
    badge: str = "USD",
    red: bool = False,
) -> Tuple[QWidget, QLabel]:
    """
    QB-style amount display: currency badge on left + large bold value on right.
    Returns (container_widget, value_label).
    """
    w = QWidget()
    w.setStyleSheet("background:transparent;")
    vl = QVBoxLayout(w)
    vl.setContentsMargins(0, 0, 0, 0)
    vl.setSpacing(3)

    lbl = QLabel(label_text)
    lbl.setStyleSheet(
        f"color:{_T2};font-size:9px;font-weight:600;letter-spacing:0.8px;"
        f"font-family:'Segoe UI';background:transparent;"
    )
    vl.addWidget(lbl)

    box = QFrame()
    box_bg = _QB_RED_BG if red else _BG
    box.setStyleSheet(
        f"QFrame{{background:{box_bg};border:1px solid {_BORDER};border-radius:4px;}}"
    )
    box.setFixedHeight(34)
    hl = QHBoxLayout(box)
    hl.setContentsMargins(0, 0, 0, 0)
    hl.setSpacing(0)

    badge_lbl = QLabel(badge)
    badge_lbl.setFixedWidth(40)
    badge_lbl.setAlignment(Qt.AlignCenter)
    badge_bg = _QB_RED_BG if red else _QB_HDR_BG
    badge_fg = _QB_RED_DARK if red else _QB_HDR_FG
    badge_lbl.setStyleSheet(
        f"QLabel{{background:{badge_bg};border:none;"
        f"border-right:1px solid {_BORDER};"
        f"border-top-left-radius:4px;border-bottom-left-radius:4px;"
        f"color:{badge_fg};font-size:10px;font-weight:700;"
        f"font-family:'Segoe UI';}}"
    )
    hl.addWidget(badge_lbl)

    val_lbl = QLabel("0.00")
    val_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    val_fg = _QB_RED_DARK if red else _QB_HDR_FG
    val_lbl.setStyleSheet(
        f"QLabel{{color:{val_fg};font-size:14px;font-weight:700;"
        f"font-family:'Segoe UI';background:transparent;padding:0 10px;}}"
    )
    hl.addWidget(val_lbl, 1)
    vl.addWidget(box)
    return w, val_lbl


# ── Main widget / persisted upload flow ───────────────────────────────────────

_AF_DETAIL_HEADERS = [
    "S/NO", "TRUCK", "DAYS", "NON-TRANS", "TRANS", "RATE/DAY",
    "TOTAL TAHMEED", "TOTAL INVOICE", "VARIANCE", "REMARKS",
]
_AF_TEMPLATE_TITLE = "Afritrack Schedule — Schedule of Differences"
_AF_TEMPLATE_FILENAME = "Afritrack_Import_Template.xlsx"


def _afritrack_fill_row(t: QTableWidget, r: int, rec: dict) -> None:
    variance = float(rec.get("variance", 0) or 0)
    values = [
        str(rec.get("row_index", r + 1)),
        rec.get("truck", ""),
        _fmt_num(rec.get("days"), decimals=0) if rec.get("days") is not None else "—",
        _fmt_num(rec.get("non_trans_days"), decimals=0) if rec.get("non_trans_days") is not None else "—",
        _fmt_num(rec.get("trans_days"), decimals=0) if rec.get("trans_days") is not None else "—",
        _fmt_num(rec.get("rate_per_day"), decimals=6) if rec.get("rate_per_day") is not None else "—",
        _fmt_num(rec.get("total_tahmeed"), decimals=2) if rec.get("total_tahmeed") is not None else "—",
        _fmt_num(rec.get("total_invoice"), decimals=2) if rec.get("total_invoice") is not None else "—",
        _fmt_num(variance, decimals=2),
        rec.get("remarks", ""),
    ]
    aligns = [
        Qt.AlignCenter | Qt.AlignVCenter, Qt.AlignLeft | Qt.AlignVCenter,
        Qt.AlignRight | Qt.AlignVCenter, Qt.AlignRight | Qt.AlignVCenter,
        Qt.AlignRight | Qt.AlignVCenter, Qt.AlignRight | Qt.AlignVCenter,
        Qt.AlignRight | Qt.AlignVCenter, Qt.AlignRight | Qt.AlignVCenter,
        Qt.AlignRight | Qt.AlignVCenter, Qt.AlignLeft | Qt.AlignVCenter,
    ]
    for c, val in enumerate(values):
        color = ""
        if c == 8:
            color = _RED if variance < -0.005 else (_GREEN if variance > 0.005 else "")
        t.setItem(r, c, _cell(val, aligns[c], mono=False, color=color))
    _finish_table_row(t, r)


class _AfritrackAllEntries(_LiftedFiltersMixin, _FeedExportMixin, QWidget):
    _export_title = "Afritrack"
    _export_filename = "Afritrack"
    _export_headers = _AF_DETAIL_HEADERS
    _export_row_fn = staticmethod(_afritrack_export_row)
    _export_svc = "get_afritrack_all_records"

    """Flat, filterable list of every Afritrack record with infinite scroll.

    Filter controls live in the feed chrome bar; table only here (no totals).
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._search = ""
        self._year = 0
        self._month = 0
        self._loaded = 0
        self._total = 0
        self._loading = False
        self._build()

    def _build_filter_controls(self) -> None:
        """Create filter widgets for the parent chrome bar (not laid out here)."""
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Search truck, remarks, period, file…")
        self._search_edit.setMinimumWidth(220)
        self._search_edit.setMaximumWidth(320)
        self._search_edit.setStyleSheet(_input_ss())
        self._search_edit.textChanged.connect(self._on_search)

        self._year_cb = QComboBox()
        self._year_cb.addItem("All Years", 0)
        self._year_cb.setFixedWidth(110)
        self._year_cb.setStyleSheet(_input_ss())
        self._year_cb.currentIndexChanged.connect(self._on_year)

        self._month_cb = QComboBox()
        for label, val in _TOLL_MONTHS:
            self._month_cb.addItem(label, val)
        self._month_cb.setFixedWidth(130)
        self._month_cb.setStyleSheet(_input_ss())
        self._month_cb.setEnabled(False)
        self._month_cb.currentIndexChanged.connect(self._on_month)

        self._date_host = QWidget()
        self._date_host.setStyleSheet("background:transparent;")
        date_hl = QHBoxLayout(self._date_host)
        date_hl.setContentsMargins(0, 0, 0, 0)
        date_hl.setSpacing(8)
        self._from_date, self._to_date = add_from_to_editors(
            date_hl, self._reset_and_load, input_ss=_input_ss(), lbl_factory=_lbl,
            optional=True,
        )
        self._register_chrome_filters(
            self._search_edit, self._year_cb, self._month_cb, self._date_host,
        )

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        self._build_filter_controls()
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(6)

        self._table = _make_table(_AF_DETAIL_HEADERS)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self._table.horizontalHeader().setStretchLastSection(True)
        widths = [56, 120, 70, 90, 70, 90, 120, 120, 100, 180]
        for i, w in enumerate(widths):
            self._table.setColumnWidth(i, w)
        self._table.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self._sort_state = wire_feed_table_sort(
            self._table, AFRITRACK_DETAIL_SORT,
            default_field="import_date", default_asc=False,
            on_sort_changed=_feed_sort_reload(self),
        )
        _bind_feed_columns(self._table, "afritrack")
        vl.addWidget(self._table, 1)

        self._status_lbl = _lbl("", size=11, color=_TM)
        self._status_lbl.setAlignment(Qt.AlignCenter)
        vl.addWidget(self._status_lbl)

    def refresh(self) -> None:
        asyncio.ensure_future(self._reload_years_and_data())

    async def _reload_years_and_data(self) -> None:
        from tahmeed.services import accountant_service as svc
        # Overlay before the years query so the tab never looks idle/blank.
        self._begin_feed_loading()
        try:
            years = await svc.get_afritrack_available_years()
        except Exception:
            years = []
        self._year = _populate_year_combo(self._year_cb, years, self._year)
        if self._year <= 0:
            self._month = 0
            self._month_cb.blockSignals(True)
            self._month_cb.setCurrentIndex(0)
            self._month_cb.setEnabled(False)
            self._month_cb.blockSignals(False)
        self._reset_and_load()

    def _effective_month(self) -> int:
        return self._month if self._year > 0 else 0

    def _reset_and_load(self) -> None:
        self._loaded = 0
        self._total = 0
        self._table.setRowCount(0)
        asyncio.ensure_future(self._load_initial())

    def _update_status(self) -> None:
        if self._loading:
            suffix = "  •  Loading…"
        elif self._loaded >= self._total:
            suffix = ""
        else:
            suffix = "  •  Scroll down for more"
        self._status_lbl.setText(f"Showing {self._loaded:,} of {self._total:,}{suffix}")

    async def _load_initial(self) -> None:
        if self._loading:
            return
        self._loading = True
        self._begin_feed_loading()
        self._update_status()
        try:
            from tahmeed.services import accountant_service as svc
            month = self._effective_month()
            try:
                recs, total = await asyncio.gather(
                    svc.get_afritrack_all_records(self._search, self._year, month, limit=_SCROLL_CHUNK, skip=0, **self._date_kw(), **sort_kw(self._sort_state)),
                    svc.count_afritrack_all_records(self._search, self._year, month, **self._date_kw()),
                )
            except Exception:
                self._status_lbl.setText("Failed to load records.")
                return

            self._total = total
            self._append_rows(recs)
            self._loaded = len(recs)
            self._update_status()
        finally:
            self._loading = False
            self._end_feed_loading()
        self._maybe_fill_viewport()

    async def _load_more(self) -> None:
        if self._loading or self._loaded >= self._total:
            return
        self._loading = True
        self._update_status()
        from tahmeed.services import accountant_service as svc
        month = self._effective_month()
        try:
            recs = await svc.get_afritrack_all_records(
                self._search, self._year, month,
                limit=_SCROLL_CHUNK, skip=self._loaded, **self._date_kw(), **sort_kw(self._sort_state),
            )
        except Exception:
            self._loading = False
            self._update_status()
            return
        if recs:
            self._append_rows(recs)
            self._loaded += len(recs)
        self._loading = False
        self._update_status()
        self._maybe_fill_viewport()

    def _append_rows(self, recs: List[dict]) -> None:
        for rec in recs:
            r = self._table.rowCount()
            self._table.insertRow(r)
            _afritrack_fill_row(self._table, r, rec)

    def _maybe_fill_viewport(self) -> None:
        """Keep loading while content fits the viewport (no scrollbar yet)."""
        if self._loading or self._loaded >= self._total:
            return
        bar = self._table.verticalScrollBar()
        if bar.maximum() <= 0:
            asyncio.ensure_future(self._load_more())

    def _on_scroll(self, value: int) -> None:
        bar = self._table.verticalScrollBar()
        if bar.maximum() <= 0:
            self._maybe_fill_viewport()
            return
        if value >= bar.maximum() - 24:
            asyncio.ensure_future(self._load_more())

    def _on_search(self, text: str) -> None:
        self._search = text
        self._reset_and_load()

    def _date_kw(self) -> dict:
        if not hasattr(self, "_from_date"):
            return {}
        df, dt = read_from_to(self._from_date, self._to_date, optional=True)
        return {"date_from": df, "date_to": dt}

    def _on_year(self, _idx: int) -> None:
        self._year = int(self._year_cb.currentData() or 0)
        has_year = self._year > 0
        self._month_cb.setEnabled(has_year)
        if not has_year:
            self._month_cb.blockSignals(True)
            self._month_cb.setCurrentIndex(0)
            self._month_cb.blockSignals(False)
            self._month = 0
        if hasattr(self, "_from_date"):
            sync_from_to(
                self._from_date, self._to_date, self._year, self._month, optional=True,
            )
        self._reset_and_load()

    def _on_month(self, _idx: int) -> None:
        self._month = int(self._month_cb.currentData() or 0)
        if hasattr(self, "_from_date"):
            sync_from_to(
                self._from_date, self._to_date, self._year, self._month, optional=True,
            )
        self._reset_and_load()

    def _clear_filters(self) -> None:
        self._year, self._month = clear_list_filters(
            search_edit=self._search_edit,
            year_cb=self._year_cb,
            month_cb=self._month_cb,
            from_edit=self._from_date,
            to_edit=self._to_date,
        )
        reset_feed_sort(self._sort_state)
        self._reset_and_load()


def _afritrack_rows_to_records(
    rows: List[List[str]],
    period: str,
    source_filename: str,
    upload_id: str,
    inst_t: float,
    inst_i: float,
    bal_mar: float,
    vat_rate: float = 18.0,
    inst_label: str = "Installation Fees",
    total_label: str = "",
    statement_tahmeed: float = 0.0,
    statement_invoice: float = 0.0,
) -> List[dict]:
    records: List[dict] = []
    for row_idx, row in enumerate(rows, 1):
        truck = str(row[_AF_COL_TRUCK] or "").strip() if len(row) > _AF_COL_TRUCK else ""
        if not truck:
            continue
        total_t = _af_flt(row[_AF_COL_TOTAL_T]) if len(row) > _AF_COL_TOTAL_T else 0.0
        total_i = _af_flt(row[_AF_COL_TOTAL_I]) if len(row) > _AF_COL_TOTAL_I else 0.0
        if len(row) > _AF_COL_VAR and str(row[_AF_COL_VAR] or "").strip() not in ("", "-", "—"):
            variance = _af_flt(row[_AF_COL_VAR])
        else:
            variance = total_t - total_i
        records.append({
            "feed_type": "afritrack",
            "upload_id": upload_id,
            "source_filename": source_filename,
            "period": period,
            "row_index": row_idx,
            "truck": truck,
            "days": _af_flt(row[_AF_COL_DAYS]) if len(row) > _AF_COL_DAYS else 0.0,
            "non_trans_days": _af_flt(row[_AF_COL_NTRANS]) if len(row) > _AF_COL_NTRANS else 0.0,
            "trans_days": _af_flt(row[_AF_COL_TRANS]) if len(row) > _AF_COL_TRANS else 0.0,
            "rate_per_day": _af_flt(row[_AF_COL_RATE]) if len(row) > _AF_COL_RATE else 0.0,
            "total_tahmeed": total_t,
            "total_invoice": total_i,
            "variance": variance,
            "remarks": str(row[_AF_COL_REMARKS] or "").strip() if len(row) > _AF_COL_REMARKS else "",
            "installation_tahmeed": inst_t,
            "installation_invoice": inst_i,
            "balance_mar": bal_mar,
            "vat_rate": vat_rate,
            "installation_label": inst_label,
            "total_payable_label": total_label,
            "statement_tahmeed": statement_tahmeed,
            "statement_invoice": statement_invoice,
        })
    return records


class _AfritrackUploadBrowse(_UploadBrowseChromeMixin, QWidget):
    upload_clicked = Signal(object)
    delete_clicked = Signal(object)
    bulk_delete_clicked = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._uploads: List[dict] = []
        self._build()

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)

        headers = upload_browse_headers(
            ["UPLOAD DATE", "PERIOD", "FILE", "ROWS", "TAHMEED", "INVOICE", "VARIANCE"]
        )
        self._table = _make_table(headers)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.setColumnWidth(1, 150)
        self._table.setColumnWidth(2, 95)
        self._table.setColumnWidth(3, 220)
        self._table.setColumnWidth(4, 70)
        self._table.setColumnWidth(5, 110)
        self._table.setColumnWidth(6, 110)
        self._table.setColumnWidth(7, 110)
        _bind_feed_columns(self._table, "afritrack_browse_act")
        self._finish_upload_browse_columns()
        self._table.setCursor(Qt.PointingHandCursor)
        self._table.cellClicked.connect(self._on_browse_cell_clicked)
        self._table.setContextMenuPolicy(Qt.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._on_menu)
        self._add_upload_browse_toolbar(vl)
        vl.addWidget(self._table, 1)

        self._park_browse_totals(_TotalsBar([
            ("t", "Tahmeed "),
            ("i", "Invoice "),
            ("v", "Variance "),
            ("c", "Rows "),
        ], chrome=True))

    def refresh(self) -> None:
        asyncio.ensure_future(self._load())

    async def _load(self) -> None:
        from tahmeed.services import accountant_service as svc
        _show_widget_loading(self, "Loading Afritrack uploads…")
        try:
            try:
                uploads = await svc.get_afritrack_uploads()
            except Exception:
                uploads = []
            self._uploads = uploads
            self._fill(uploads)

        finally:
            _hide_widget_loading(self)

    def _fill(self, uploads: List[dict]) -> None:
        t = self._table
        t.setRowCount(0)
        total_t = total_i = total_v = 0.0
        total_c = 0
        for up in uploads:
            r = t.rowCount()
            t.insertRow(r)
            import_dt = up.get("import_date")
            date_str = import_dt.strftime("%d %b %Y  %H:%M") if isinstance(import_dt, datetime) else "—"
            count = int(up.get("record_count", 0))
            tah = float(up.get("total_tahmeed", 0) or 0)
            inv = float(up.get("total_invoice", 0) or 0)
            var = float(up.get("total_variance", 0) or 0)
            t.setItem(r, 1, _cell(date_str))
            t.setItem(r, 2, _cell(up.get("period") or "—"))
            t.setItem(r, 3, _cell(up.get("source_filename") or "Unknown"))
            t.setItem(r, 4, _cell(f"{count:,}", Qt.AlignCenter | Qt.AlignVCenter))
            t.setItem(r, 5, _cell(_fmt_num(tah, decimals=2), Qt.AlignRight | Qt.AlignVCenter, mono=True))
            t.setItem(r, 6, _cell(_fmt_num(inv, decimals=2), Qt.AlignRight | Qt.AlignVCenter, mono=True))
            t.setItem(r, 7, _cell(
                _fmt_num(var, decimals=2), Qt.AlignRight | Qt.AlignVCenter, mono=True,
                color=_RED if var < 0 else (_GREEN if var > 0 else ""),
            ))
            self._put_upload_row_chrome(r)
            _finish_table_row(t, r)
            total_t += tah; total_i += inv; total_v += var; total_c += count
        self._totals.set_total("t", total_t, "USD ")
        self._totals.set_total("i", total_i, "USD ")
        self._totals.set_total("v", total_v, "USD ")
        self._totals.set_total("c", total_c, "")
        self._sync_bulk_delete_btn()

    def _on_menu(self, pos) -> None:
        row = self._table.rowAt(pos.y())
        if not (0 <= row < len(self._uploads)):
            return
        menu = apply_light_menu(QMenu(self))
        act = menu.addAction("Delete this upload")
        if menu.exec(self._table.viewport().mapToGlobal(pos)) == act:
            self.delete_clicked.emit(self._uploads[row])


class _AfritrackUploadDetail(_UploadDetailChromeMixin, _FeedExportMixin, QWidget):
    _export_title = "Afritrack Upload"
    _export_filename = "Afritrack_Upload"
    _export_headers = _AF_DETAIL_HEADERS
    _export_row_fn = staticmethod(_afritrack_export_row)
    _export_svc = "get_afritrack_upload_records"
    _export_kind = "upload"

    back_requested = Signal()
    delete_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._upload_id = ""
        self._upload_doc: dict = {}
        self._loaded = 0
        self._total = 0
        self._loading = False
        self._search = ""
        self._build()

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)

        self._add_upload_detail_nav(vl)
        self._add_upload_detail_filter_row(
            vl,
            placeholder="Search truck or remarks…",
            on_search=self._on_search,
            search_width=280,
        )

        self._table = _make_table(_AF_DETAIL_HEADERS)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self._table.horizontalHeader().setStretchLastSection(True)
        widths = [56, 120, 70, 90, 70, 90, 120, 120, 100, 180]
        for i, w in enumerate(widths):
            self._table.setColumnWidth(i, w)
        self._table.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self._sort_state = wire_feed_table_sort(
            self._table, AFRITRACK_DETAIL_SORT,
            default_field="import_date", default_asc=False,
            on_sort_changed=_feed_sort_reload(self),
        )
        _bind_feed_columns(self._table, "afritrack")
        vl.addWidget(self._table, 1)

        self._footer = _AfritrackFooter()
        self._table.horizontalHeader().sectionResized.connect(
            lambda *_: self._footer.sync_columns(self._table)
        )
        vl.addWidget(self._footer)

        self._status_lbl = _lbl("", size=11, color=_TM)
        self._status_lbl.setAlignment(Qt.AlignCenter)
        vl.addWidget(self._status_lbl)

    def load_upload(self, upload_doc: dict) -> None:
        self._upload_doc = upload_doc
        self._upload_id = str(upload_doc.get("_id") or "")
        period = upload_doc.get("period") or "—"
        filename = upload_doc.get("source_filename") or "Unknown file"
        count = int(upload_doc.get("record_count", 0))
        self._crumb_lbl.setText(f"Uploads  ›  {period}")
        self._info_lbl.setText(f"{filename}   •   {period}   •   {count:,} rows")
        self._search = ""
        self._search_edit.blockSignals(True)
        self._search_edit.setText("")
        self._search_edit.blockSignals(False)
        self._refresh_footer()
        self._reset_and_load()

    def _refresh_footer(self, totals: Optional[dict] = None) -> None:
        doc = dict(self._upload_doc or {})
        if totals:
            if not _af_num(doc.get("statement_tahmeed")):
                doc["total_tahmeed"] = totals.get("total_tahmeed", doc.get("total_tahmeed"))
                doc["total_invoice"] = totals.get("total_invoice", doc.get("total_invoice"))
        _apply_afritrack_statement_footer(self._footer, doc)
        self._footer.sync_columns(self._table)
        self._footer.show()

    def _reset_and_load(self) -> None:
        self._loaded = 0
        self._total = 0
        self._table.setRowCount(0)
        asyncio.ensure_future(self._load_initial())

    def _update_status(self) -> None:
        if self._loading:
            suffix = "  •  Loading…"
        elif self._loaded >= self._total:
            suffix = ""
        else:
            suffix = "  •  Scroll down for more"
        self._status_lbl.setText(f"Showing {self._loaded:,} of {self._total:,}{suffix}")

    async def _load_initial(self) -> None:
        from tahmeed.services import accountant_service as svc
        if not self._upload_id or self._loading:
            return
        self._loading = True
        self._begin_feed_loading()
        self._update_status()
        try:
            try:
                recs, total, totals = await asyncio.gather(
                    svc.get_afritrack_upload_records(
                        self._upload_id, self._search, _SCROLL_CHUNK, 0,
                        **sort_kw(self._sort_state),
                    ),
                    svc.count_afritrack_upload_records(self._upload_id, self._search),
                    svc.get_afritrack_upload_totals(self._upload_id, ""),
                )
            except Exception:
                self._status_lbl.setText("Failed to load records.")
                return
            self._total = total
            self._append_rows(recs)
            self._loaded = len(recs)
            self._refresh_footer(totals)
            self._update_status()
        finally:
            self._loading = False
            self._end_feed_loading()
        self._maybe_fill_viewport()

    async def _load_more(self) -> None:
        from tahmeed.services import accountant_service as svc
        if not self._upload_id or self._loading or self._loaded >= self._total:
            return
        self._loading = True
        self._update_status()
        try:
            recs = await svc.get_afritrack_upload_records(
                self._upload_id, self._search, _SCROLL_CHUNK, self._loaded,
                **sort_kw(self._sort_state),
            )
        except Exception:
            self._loading = False
            self._update_status()
            return
        if recs:
            self._append_rows(recs)
            self._loaded += len(recs)
        self._loading = False
        self._update_status()
        self._maybe_fill_viewport()

    def _append_rows(self, recs: List[dict]) -> None:
        for rec in recs:
            r = self._table.rowCount()
            self._table.insertRow(r)
            _afritrack_fill_row(self._table, r, rec)

    def _maybe_fill_viewport(self) -> None:
        """Keep loading while content fits the viewport (no scrollbar yet)."""
        if self._loading or self._loaded >= self._total:
            return
        bar = self._table.verticalScrollBar()
        if bar.maximum() <= 0:
            asyncio.ensure_future(self._load_more())

    def _on_search(self, text: str) -> None:
        self._search = text
        self._reset_and_load()

    def _on_scroll(self, value: int) -> None:
        bar = self._table.verticalScrollBar()
        if bar.maximum() <= 0:
            self._maybe_fill_viewport()
            return
        if value >= bar.maximum() - 24:
            asyncio.ensure_future(self._load_more())


class AfritrackWidget(_FeedRibbonPageMixin, QWidget):
    """Afritrack Schedule: title + QB-style ribbon + filters left / tabs right."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # Dashboard shows this shell first, then schedule_call(refresh) so the
        # tab switch is instant — do not load data inside __init__.
        self._build()

    def _build(self) -> None:
        from tahmeed.ui.widgets.feed_ribbon_toolbar import FeedRibbonToolbar

        self.setStyleSheet(f"background:{_BG};")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(16, 12, 16, 12)
        vl.setSpacing(8)

        vl.addWidget(_PageHeader("Afritrack Schedule", "mdi.satellite-variant"))

        self._ribbon = FeedRibbonToolbar(
            import_label="Import from\nExcel",
            import_tip="Import Afritrack schedule spreadsheet",
        )
        self._wire_feed_ribbon()
        vl.addWidget(self._ribbon)

        self._tabs = _SegmentTabBar(
            ["All Entries", "Uploads", "Skipped"], stretch=False,
        )
        chrome, self._chrome_filters = _make_feed_chrome_bar(self._tabs)
        vl.addWidget(chrome)

        self._main_stack = QStackedWidget()
        self._main_stack.setStyleSheet("background:transparent;")

        self._all_entries = _AfritrackAllEntries()
        self._main_stack.addWidget(self._all_entries)

        upload_host = QWidget()
        upload_host.setStyleSheet("background:transparent;")
        upload_vl = QVBoxLayout(upload_host)
        upload_vl.setContentsMargins(0, 0, 0, 0)
        upload_vl.setSpacing(0)

        self._upload_stack = QStackedWidget()
        self._upload_stack.setStyleSheet("background:transparent;")

        self._browse = _AfritrackUploadBrowse()
        self._browse.upload_clicked.connect(self._show_detail)
        self._browse.delete_clicked.connect(self._on_delete_upload)
        self._browse.bulk_delete_clicked.connect(self._on_bulk_delete_uploads)
        self._upload_stack.addWidget(self._browse)

        self._detail = _AfritrackUploadDetail()
        self._detail.back_requested.connect(self._show_browse)
        self._detail.delete_requested.connect(self._on_delete_upload)
        self._upload_stack.addWidget(self._detail)

        upload_vl.addWidget(self._upload_stack, 1)
        self._main_stack.addWidget(upload_host)

        from tahmeed.ui.accountant.skipped_trucks_tab import SkippedTrucksTab
        self._skipped = SkippedTrucksTab("afritrack")
        _bind_skipped_segment_badge(
            self._tabs, 2, self._skipped, feed_key="afritrack"
        )
        self._main_stack.addWidget(self._skipped)

        self._tabs.tab_changed.connect(self._on_main_tab)
        vl.addWidget(self._main_stack, 1)
        self._sync_chrome_for_tab(0)

    def _on_main_tab(self, idx: int) -> None:
        self._main_stack.setCurrentIndex(idx)
        self._sync_chrome_for_tab(idx)
        if idx == 1:
            self._show_browse()
        elif idx == 2:
            self._skipped.refresh()

    def refresh(self) -> None:
        # Default pane only — Uploads/Skipped refresh on first visit.
        self._all_entries.refresh()

    def _show_browse(self) -> None:
        self._upload_stack.setCurrentIndex(0)
        self._browse.refresh()
        self._sync_upload_chrome()

    def _show_detail(self, upload_doc: dict) -> None:
        self._tabs.set_index(1, emit=False)
        self._main_stack.setCurrentIndex(1)
        self._upload_stack.setCurrentIndex(1)
        self._detail.load_upload(upload_doc)
        self._sync_upload_chrome()

    def _download_template(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Import Template",
            _AF_TEMPLATE_FILENAME,
            "Excel Files (*.xlsx)",
        )
        if not path:
            return
        try:
            _write_xlsx_template(path, _AF_TEMPLATE_TITLE, _AF_DETAIL_HEADERS)
            QMessageBox.information(
                self, "Template Saved",
                f"Empty template saved to:\n{path}\n\n"
                "Fill in your data using the column headers shown, then import the file.",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Template Error", str(exc))

    def _open_import(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Afritrack Schedule", "",
            "Excel Files (*.xlsx *.xls);;All Files (*)",
        )
        if not path:
            return
        asyncio.ensure_future(self._do_import(path))

    async def _do_import(self, path: str) -> None:
        from tahmeed.services import accountant_service as svc
        from tahmeed.ui.accountant.import_truck_gate import run_import_truck_gate
        from tahmeed.ui.widgets.upload_busy import UploadBusy
        try:
            with UploadBusy(self, f"Reading {Path(path).name}…", title="Import"):
                parsed = _read_afritrack_file(path)
        except Exception as exc:
            QMessageBox.critical(self, "Import Error", str(exc))
            return
        if not parsed.rows:
            QMessageBox.warning(self, "Nothing Found", "No Afritrack truck rows were found in that file.")
            return
        source_filename = Path(path).name
        period = Path(path).stem.replace("_", " ")
        upload_id = str(uuid.uuid4())
        records = _afritrack_rows_to_records(
            parsed.rows, period, source_filename, upload_id,
            parsed.inst_t, parsed.inst_i, parsed.bal_mar, parsed.vat_rate,
            inst_label=parsed.inst_label,
            total_label=parsed.total_label,
            statement_tahmeed=parsed.statement_tahmeed,
            statement_invoice=parsed.statement_invoice,
        )
        try:
            gate = await run_import_truck_gate(
                self,
                records,
                feed_key="afritrack",
                upload_id=upload_id,
                source_filename=source_filename,
                sheet_label=period,
                can_add=True,
            )
            if gate.aborted:
                return
            skipped = gate.skipped_count
            if not gate.rows:
                msg = "No rows imported."
                if skipped:
                    msg += f" {skipped:,} parked in Skipped for follow-up."
                    QMessageBox.information(self, "Import", msg)
                    self._tabs.set_index(2)
                    self._skipped.refresh()
                else:
                    QMessageBox.warning(self, "Import", msg)
                return
            total = len(gate.rows)
            with UploadBusy(
                self, f"Saving {total:,} rows…", title="Import"
            ) as busy:
                async def _on_progress(done: int, tot: int) -> None:
                    busy.update(
                        f"Saving {done:,} of {tot:,} rows…",
                        value=done,
                        maximum=max(1, tot),
                    )
                    await busy.tick()

                busy.update(
                    f"Saving 0 of {total:,} rows…",
                    value=0,
                    maximum=max(1, total),
                )
                await busy.tick()
                saved = await svc.save_imported_feed(
                    gate.rows, progress=_on_progress
                )
        except Exception as exc:
            QMessageBox.critical(self, "Import Error", str(exc))
            return
        msg = f"Imported {saved:,} Afritrack rows."
        if skipped:
            msg += f"\n{skipped:,} parked in Skipped for follow-up."
        QMessageBox.information(self, "Import Complete", msg)
        self._all_entries.refresh()
        if skipped:
            self._skipped.refresh()
        try:
            uploads = await svc.get_afritrack_uploads()
        except Exception:
            uploads = []
        doc = next((u for u in uploads if str(u.get("_id")) == upload_id), None)
        if doc is not None:
            self._show_detail(doc)
        elif skipped:
            self._tabs.set_index(2)
        else:
            self._show_browse()
            self._tabs.set_index(1)

    def _on_delete_upload(self, upload_doc: dict) -> None:
        from tahmeed.ui.accountant.feed_upload_actions import confirm_move_upload_to_trash
        upload_id = str(upload_doc.get("_id") or "")
        if not upload_id:
            return
        filename = str(
            upload_doc.get("source_filename")
            or upload_doc.get("period")
            or "Afritrack upload"
        )
        count = int(upload_doc.get("record_count", 0))
        if not confirm_move_upload_to_trash(self, filename=filename, count=count):
            return
        from tahmeed.ui.async_utils import schedule_coro
        schedule_coro(self._delete_upload(upload_id, filename))

    async def _delete_upload(self, upload_id: str, filename: str = "") -> None:
        from tahmeed.ui.accountant.feed_upload_actions import soft_delete_upload_with_undo
        await soft_delete_upload_with_undo(
            self,
            feed_slug="afritrack",
            upload_id=upload_id,
            filename=filename,
            on_done=lambda: (self._all_entries.refresh(), self._show_browse()),
        )


    def _on_bulk_delete_uploads(self, docs: list) -> None:
        _start_bulk_upload_delete(
            self,
            docs,
            feed_slug="afritrack",
            on_done=lambda: (self._all_entries.refresh(), self._show_browse()),
        )

# ═══════════════════════════════════════════════════════════════════════════════
#  Insurance helpers — QB-style table, file readers, import dialog, exporters
# ═══════════════════════════════════════════════════════════════════════════════

_INS_MONTHS = [
    "All Months", "JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY",
    "JUNE", "JULY", "AUGUST", "SEPTEMBER", "OCTOBER", "NOVEMBER", "DECEMBER",
]


def _ins_make_table(headers: List[str]) -> QTableWidget:
    """Insurance / COMESA tables — same compact scheme as other separate expenses."""
    return _make_table(headers)


class _InsTotalsBar(QFrame):
    """Flexible totals footer bar for insurance widgets."""

    def __init__(
        self,
        labels: List[Tuple[str, str, str]],   # (key, display_label, num_prefix)
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setFixedHeight(38)
        self.setStyleSheet(
            f"QFrame{{background:{_QB_HDR_BG};border-top:2px solid #BFDBFE;"
            "border-bottom-left-radius:6px;border-bottom-right-radius:6px;}"
        )
        hl = QHBoxLayout(self)
        hl.setContentsMargins(16, 0, 16, 0)
        hl.setSpacing(32)

        self._map: Dict[str, Tuple[QLabel, str]] = {}
        for key, display_label, num_prefix in labels:
            sub = QWidget()
            sub.setStyleSheet("background:transparent;")
            sub_hl = QHBoxLayout(sub)
            sub_hl.setContentsMargins(0, 0, 0, 0)
            sub_hl.setSpacing(4)
            sub_hl.addWidget(_lbl(display_label + ":", size=11, weight=600,
                                   color=_QB_HDR_FG))
            val = _lbl("—", size=12, weight=700, color=_QB_BOLD_FG)
            sub_hl.addWidget(val)
            self._map[key] = (val, num_prefix)
            hl.addWidget(sub)
        hl.addStretch()

    def set_value(self, key: str, value: float, decimals: int = 0) -> None:
        if key in self._map:
            lbl, prefix = self._map[key]
            lbl.setText(_fmt_num(value, prefix=prefix, decimals=decimals))

    def set_text(self, key: str, text: str) -> None:
        if key in self._map:
            self._map[key][0].setText(text)


# ── COMESA file reader ─────────────────────────────────────────────────────────

def _read_comesa_rows(path: str) -> List[dict]:
    if not _HAS_OPENPYXL:
        raise RuntimeError("openpyxl is required to import COMESA files.")
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = next(
        (wb[n] for n in wb.sheetnames if "comesa" in n.lower()),
        wb.active,
    )
    records: List[dict] = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not row or row[0] is None:
            continue
        try:
            int(row[0])
        except (TypeError, ValueError):
            continue

        card_no = str(row[2] or "").strip() if len(row) > 2 else ""
        if not card_no:
            continue

        name      = str(row[1] or "").strip() if len(row) > 1 else ""
        vf        = _fmt_date(row[3]) if (len(row) > 3 and row[3]) else ""
        vt        = _fmt_date(row[4]) if (len(row) > 4 and row[4]) else ""
        truck_reg = str(row[5] or "").strip() if len(row) > 5 else ""
        raw_p     = row[6] if len(row) > 6 else None
        try:
            premium = float(raw_p) if raw_p is not None else 0.0
        except (TypeError, ValueError):
            premium = 0.0
        month = str(row[7] or "").strip().upper() if len(row) > 7 else ""

        records.append({
            "feed_type":  "comesa",
            "name":       name,
            "card_no":    card_no,
            "valid_from": vf,
            "valid_to":   vt,
            "truck_reg":  truck_reg,
            "premium":    premium,
            "month":      month,
            "dedup_id":   card_no,
        })
    return records


# ── Third Party file reader ────────────────────────────────────────────────────

def _read_third_party_rows(path: str) -> List[dict]:
    if not _HAS_OPENPYXL:
        raise RuntimeError("openpyxl is required to import Third Party files.")
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = next(
        (wb[n] for n in wb.sheetnames
         if "third" in n.lower() or "party" in n.lower()),
        wb.active,
    )
    records: List[dict] = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not row:
            continue

        # ── PAID block: cols A(0)–H(7) ──────────────────────────────────────
        if row[0] is not None:
            try:
                int(row[0])
            except (TypeError, ValueError):
                pass
            else:
                reg_no = str(row[3] or row[2] or "").strip() if len(row) > 3 else ""
                name   = str(row[1] or "").strip() if len(row) > 1 else ""
                raw_p  = row[4] if len(row) > 4 else None
                month  = str(row[7] or "").strip().upper() if len(row) > 7 else ""
                if reg_no:
                    try:
                        prem = float(raw_p) if raw_p is not None else 0.0
                    except (TypeError, ValueError):
                        prem = 0.0
                    vat   = round(prem * 0.18, 2)
                    total = round(prem + vat, 2)
                    records.append({
                        "feed_type":     "third_party",
                        "name":          name,
                        "reg_no":        reg_no,
                        "premium":       prem,
                        "vat":           vat,
                        "total_premium": total,
                        "month":         month,
                        "status":        "PAID",
                        "dedup_id":      f"{reg_no}|{month}|PAID",
                    })

        # ── UNPAID block: cols L(11)–Q(16) ──────────────────────────────────
        if len(row) > 11 and row[11] is not None:
            name_u  = str(row[11] or "").strip()
            reg_u   = str(row[12] or "").strip() if len(row) > 12 else ""
            raw_pu  = row[13] if len(row) > 13 else None
            month_u = str(row[16] or "").strip().upper() if len(row) > 16 else ""
            if reg_u:
                try:
                    prem_u = float(raw_pu) if raw_pu is not None else 0.0
                except (TypeError, ValueError):
                    prem_u = 0.0
                vat_u   = round(prem_u * 0.18, 2)
                total_u = round(prem_u + vat_u, 2)
                records.append({
                    "feed_type":     "third_party",
                    "name":          name_u,
                    "reg_no":        reg_u,
                    "premium":       prem_u,
                    "vat":           vat_u,
                    "total_premium": total_u,
                    "month":         month_u,
                    "status":        "UNPAID",
                    "dedup_id":      f"{reg_u}|{month_u}|UNPAID",
                })
    return records


# ── Shared insurance import dialog ────────────────────────────────────────────

class _InsuranceImportDialog(QDialog):
    imported = Signal(int)

    def __init__(
        self,
        feed_type: str,
        reader_fn,
        preview_headers: List[str],
        preview_keys: List[str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._feed_type      = feed_type
        self._reader_fn      = reader_fn
        self._preview_hdrs   = preview_headers
        self._preview_keys   = preview_keys
        self._new_rows: List[dict] = []
        self._upload_id      = str(uuid.uuid4())
        self._source_filename = ""
        self._last_skipped   = 0
        self.setWindowTitle(f"Import — {feed_type.replace('_', ' ').title()}")
        self.setMinimumWidth(760)
        self.setStyleSheet(f"background:{_WHITE};")
        self._build()

    def _build(self) -> None:
        vl = QVBoxLayout(self)
        vl.setSpacing(12)
        vl.setContentsMargins(20, 20, 20, 20)

        self._drop = _DropZone()
        self._drop.file_dropped.connect(self._on_file)
        vl.addWidget(self._drop)

        self._browse_row = QWidget()
        self._browse_row.setStyleSheet("background:transparent;")
        brl = QHBoxLayout(self._browse_row)
        brl.setContentsMargins(0, 0, 0, 0)
        brl.setSpacing(8)
        browse_btn = _btn("Browse File", "mdi.folder-open-outline", primary=False)
        browse_btn.clicked.connect(self._browse)
        brl.addStretch()
        brl.addWidget(browse_btn)
        vl.addWidget(self._browse_row)

        self._stats_lbl = _lbl("No file loaded.", size=12, color=_T2)
        vl.addWidget(self._stats_lbl)

        vl.addWidget(_hsep())
        vl.addWidget(_lbl("Preview (first 10 rows)", size=12, weight=600))

        self._preview_tbl = _ins_make_table(self._preview_hdrs)
        self._preview_tbl.setMinimumHeight(200)
        self._preview_tbl.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeToContents
        )
        vl.addWidget(self._preview_tbl)

        vl.addWidget(_hsep())

        btn_row = QWidget()
        btn_row.setStyleSheet("background:transparent;")
        bbl = QHBoxLayout(btn_row)
        bbl.setContentsMargins(0, 0, 0, 0)
        bbl.addStretch()
        cancel_btn = _btn("Cancel", primary=False)
        cancel_btn.clicked.connect(self.reject)
        bbl.addWidget(cancel_btn)
        self._import_btn = _btn("Import Records", "mdi.check-circle-outline")
        self._import_btn.setEnabled(False)
        self._import_btn.clicked.connect(self._do_import)
        bbl.addWidget(self._import_btn)
        vl.addWidget(btn_row)

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Open File", "", "Excel (*.xlsx *.xls)"
        )
        if path:
            self._drop.set_path(path)
            self._on_file(path)

    def _on_file(self, path: str) -> None:
        from tahmeed.ui.widgets.upload_busy import UploadBusy

        self._stats_lbl.setText("Reading file…")
        self._source_filename = Path(path).name
        self._upload_id = str(uuid.uuid4())
        try:
            with UploadBusy(self, f"Reading {Path(path).name}…", title="Import"):
                records = self._reader_fn(path)
        except Exception as exc:
            self._stats_lbl.setText(f"Error reading file: {exc}")
            return
        keys = [r["dedup_id"] for r in records if r.get("dedup_id")]
        asyncio.ensure_future(self._check_dupes(records, keys))

    async def _check_dupes(self, records: List[dict], keys: List[str]) -> None:
        from tahmeed.services import accountant_service as svc
        try:
            existing = await svc.get_existing_insurance_keys(self._feed_type, keys)
        except Exception:
            existing = set()
        self._new_rows = [r for r in records if r.get("dedup_id") not in existing]
        dupes = len(records) - len(self._new_rows)
        self._stats_lbl.setText(
            f"New records: {len(self._new_rows):,}  ·  Duplicates (skipped): {dupes:,}"
        )
        self._import_btn.setEnabled(bool(self._new_rows))
        self._import_btn.setText(f"Import {len(self._new_rows):,} Records")
        self._fill_preview(self._new_rows[:10])
        _hide_import_upload_chrome(self._drop, self._browse_row)

    def _fill_preview(self, rows: List[dict]) -> None:
        t = self._preview_tbl
        t.setRowCount(0)
        for row in rows:
            r = t.rowCount()
            t.insertRow(r)
            for c, key in enumerate(self._preview_keys):
                if c >= t.columnCount():
                    break
                val = row.get(key, "")
                if isinstance(val, float):
                    val = f"{val:,.0f}" if val else ""
                t.setItem(r, c, _cell(str(val)))
            _finish_table_row(t, r)

    def _do_import(self) -> None:
        self._import_btn.setEnabled(False)
        self._import_btn.setText("Importing…")
        asyncio.ensure_future(self._async_import())

    async def _async_import(self) -> None:
        from tahmeed.services import accountant_service as svc
        from tahmeed.ui.accountant.import_truck_gate import run_import_truck_gate
        from tahmeed.services.import_truck_check import truck_field_for
        from tahmeed.ui.async_utils import pause_background_polls

        with pause_background_polls(self):
            try:
                rows = list(self._new_rows)
                skipped = 0
                if truck_field_for(self._feed_type):
                    gate = await run_import_truck_gate(
                        self,
                        rows,
                        feed_key=self._feed_type,
                        upload_id=self._upload_id,
                        source_filename=self._source_filename,
                        can_add=True,
                    )
                    if gate.aborted:
                        self._import_btn.setEnabled(True)
                        self._import_btn.setText(f"Import {len(self._new_rows):,} Records")
                        return
                    rows = gate.rows
                    skipped = gate.skipped_count
                    if not rows and skipped:
                        QMessageBox.information(
                            self,
                            "Import",
                            f"No rows imported. {skipped:,} parked in the Skipped tab "
                            "for follow-up.",
                        )
                        self._last_skipped = skipped
                        self.imported.emit(0)
                        self.accept()
                        return
                    if not rows:
                        self._import_btn.setEnabled(True)
                        self._import_btn.setText(f"Import {len(self._new_rows):,} Records")
                        return

                from tahmeed.ui.widgets.upload_busy import UploadBusy

                total = len(rows)
                with UploadBusy(
                    self, f"Saving {total:,} rows…", title="Import"
                ) as busy:
                    async def _on_progress(done: int, tot: int) -> None:
                        busy.update(
                            f"Saving {done:,} of {tot:,} rows…",
                            value=done,
                            maximum=max(1, tot),
                        )
                        await busy.tick()

                    busy.update(
                        f"Saving 0 of {total:,} rows…",
                        value=0,
                        maximum=max(1, total),
                    )
                    await busy.tick()
                    saved = await svc.save_imported_feed(
                        rows, progress=_on_progress
                    )
                self._last_skipped = skipped
                self.imported.emit(saved)
                self.accept()
            except Exception as exc:
                QMessageBox.critical(self, "Import Error", str(exc))
                self._import_btn.setEnabled(True)
                self._import_btn.setText(f"Import {len(self._new_rows):,} Records")


# ── QB-style info card shared by both insurance widgets ───────────────────────

def _ins_info_card(title: str, icon_name: str) -> Tuple[QFrame, QLabel]:
    card = QFrame()
    card.setObjectName("ins_info_card")
    card.setStyleSheet(
        f"QFrame#ins_info_card{{background:{_QB_HDR_BG};"
        "border:1px solid #BFDBFE;border-radius:8px;}"
    )
    hl = QHBoxLayout(card)
    hl.setContentsMargins(20, 14, 20, 14)
    hl.setSpacing(14)

    try:
        icon_lbl = QLabel()
        icon_lbl.setPixmap(qta.icon(icon_name, color=_QB_HDR_FG).pixmap(32, 32))
        icon_lbl.setFixedSize(32, 32)
        icon_lbl.setStyleSheet("background:transparent;")
        hl.addWidget(icon_lbl)
    except Exception:
        pass

    vl2 = QVBoxLayout()
    vl2.setSpacing(2)
    t_lbl = QLabel(title)
    t_lbl.setStyleSheet(
        f"color:{_QB_HDR_FG};font-size:18px;font-weight:700;"
        "font-family:'Segoe UI';background:transparent;"
    )
    vl2.addWidget(t_lbl)
    s_lbl = _lbl("Import records to get started", size=11, color=_T2)
    vl2.addWidget(s_lbl)
    hl.addLayout(vl2)
    hl.addStretch()
    return card, s_lbl


# ── COMESA Excel exporter ──────────────────────────────────────────────────────

def _export_comesa_xlsx(path: str, recs: List[dict]) -> None:
    if not _HAS_OPENPYXL:
        raise RuntimeError("openpyxl is required for Excel export.")
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "COMESA Covers"

    thin     = Side(border_style="thin", color="E5E7EB")
    bdr      = Border(left=thin, right=thin, top=thin, bottom=thin)
    hdr_fill = PatternFill("solid", fgColor="EFF6FF")
    hdr_font = Font(name="Calibri", bold=True, size=11, color="1E3A5F")
    alt_fill = PatternFill("solid", fgColor="F9FAFB")
    nrm_font = Font(name="Calibri", size=11)

    col_widths = [6, 30, 14, 14, 16, 16, 14, 12]
    for c, w in enumerate(col_widths, 1):
        ws.column_dimensions[get_column_letter(c)].width = w

    ws.row_dimensions[1].height = 30
    hdrs = ["S/NO", "NAME", "CARD NO.", "VALID FROM", "VALID TO",
            "TRUCK REG", "PREMIUM", "MONTH"]
    for c, label in enumerate(hdrs, 1):
        cell = ws.cell(row=1, column=c, value=label)
        cell.font = hdr_font
        cell.fill = hdr_fill
        cell.border = bdr
        cell.alignment = Alignment(horizontal="center", vertical="center")

    for ri, rec in enumerate(recs, 2):
        ws.row_dimensions[ri].height = 18
        data = [
            ri - 1,
            rec.get("name", ""),
            rec.get("card_no", ""),
            rec.get("valid_from", ""),
            rec.get("valid_to", ""),
            rec.get("truck_reg", ""),
            rec.get("premium") or None,
            rec.get("month", ""),
        ]
        aligns = ["center", "left", "center", "center", "center",
                  "center", "right", "center"]
        for ci, (val, aln) in enumerate(zip(data, aligns), 1):
            cell = ws.cell(row=ri, column=ci, value=val)
            cell.font = nrm_font
            cell.border = bdr
            cell.alignment = Alignment(horizontal=aln, vertical="center")
            if ri % 2 == 0:
                cell.fill = alt_fill

    wb.save(path)


# ── Third Party Excel exporter ────────────────────────────────────────────────

def _export_third_party_xlsx(path: str, recs: List[dict]) -> None:
    if not _HAS_OPENPYXL:
        raise RuntimeError("openpyxl is required for Excel export.")
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Third Party Covers"

    thin      = Side(border_style="thin", color="E5E7EB")
    bdr       = Border(left=thin, right=thin, top=thin, bottom=thin)
    hdr_fill  = PatternFill("solid", fgColor="EFF6FF")
    hdr_font  = Font(name="Calibri", bold=True, size=11, color="1E3A5F")
    alt_fill  = PatternFill("solid", fgColor="F9FAFB")
    paid_fill = PatternFill("solid", fgColor="DCFCE7")
    upd_fill  = PatternFill("solid", fgColor="FEF3C7")
    nrm_font  = Font(name="Calibri", size=11)

    col_widths = [6, 30, 16, 14, 14, 16, 12, 10]
    for c, w in enumerate(col_widths, 1):
        ws.column_dimensions[get_column_letter(c)].width = w

    ws.row_dimensions[1].height = 30
    hdrs = ["S/NO", "NAME", "REG. NO.", "PREMIUM", "VAT 18%",
            "TOTAL PREMIUM", "MONTH", "STATUS"]
    for c, label in enumerate(hdrs, 1):
        cell = ws.cell(row=1, column=c, value=label)
        cell.font = hdr_font
        cell.fill = hdr_fill
        cell.border = bdr
        cell.alignment = Alignment(horizontal="center", vertical="center")

    for ri, rec in enumerate(recs, 2):
        ws.row_dimensions[ri].height = 18
        status = rec.get("status", "")
        row_fill = (
            paid_fill if status == "PAID" else
            upd_fill  if status == "UNPAID" else
            (alt_fill if ri % 2 == 0 else None)
        )
        data = [
            ri - 1,
            rec.get("name", ""),
            rec.get("reg_no", ""),
            rec.get("premium") or None,
            rec.get("vat") or None,
            rec.get("total_premium") or None,
            rec.get("month", ""),
            status,
        ]
        aligns = ["center", "left", "center", "right", "right",
                  "right", "center", "center"]
        for ci, (val, aln) in enumerate(zip(data, aligns), 1):
            cell = ws.cell(row=ri, column=ci, value=val)
            cell.font = nrm_font
            cell.border = bdr
            cell.alignment = Alignment(horizontal=aln, vertical="center")
            if row_fill:
                cell.fill = row_fill

    wb.save(path)


# ═══════════════════════════════════════════════════════════════════════════════
#  COMESA Covers
# ═══════════════════════════════════════════════════════════════════════════════

_COMESA_HEADERS         = ["S/NO", "NAME", "CARD NO.", "VALID FROM",
                            "VALID TO", "TRUCK REG", "PREMIUM", "MONTH"]
_COMESA_PREVIEW_HEADERS = ["NAME", "CARD NO.", "VALID FROM", "VALID TO",
                            "TRUCK REG", "PREMIUM", "MONTH"]
_COMESA_PREVIEW_KEYS    = ["name", "card_no", "valid_from", "valid_to",
                            "truck_reg", "premium", "month"]


class ComesaWidget(_FeedRibbonPageMixin, _LiftedFiltersMixin, _FeedExportMixin, QWidget):
    """COMESA Covers: info card + QB-style ribbon + filters left / tabs right."""

    _export_title = "COMESA Covers"
    _export_filename = "COMESA_Covers"
    _export_headers = _COMESA_PREVIEW_HEADERS
    _export_row_fn = staticmethod(_comesa_export_row)
    _export_svc = "get_insurance_feed"
    _export_kind = "insurance"
    _export_feed = "comesa"

    _ribbon_filter_tab_indexes = {0}

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._page      = 1
        self._page_size = 50
        self._total     = 0
        self._search    = ""
        self._month     = ""
        # Dashboard shows this shell first, then schedule_call(refresh) so the
        # tab switch is instant — do not load data inside __init__.
        self._build()

    def _ribbon_page(self, idx: int):
        # The All Entries list lives on this widget itself.
        return self if idx == 0 else self._main_stack.widget(idx)

    def _build_filter_controls(self) -> None:
        """Create filter widgets for the chrome bar (not laid out in the page)."""
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Search card no., truck, name…")
        self._search_edit.setMinimumWidth(220)
        self._search_edit.setMaximumWidth(320)
        self._search_edit.setStyleSheet(_input_ss())
        self._search_edit.textChanged.connect(self._on_search)

        self._month_cb = QComboBox()
        for m in _INS_MONTHS:
            self._month_cb.addItem(m, "" if m == "All Months" else m)
        self._month_cb.setFixedWidth(155)
        self._month_cb.setStyleSheet(_input_ss())
        self._month_cb.currentIndexChanged.connect(self._on_month)
        self._register_chrome_filters(self._search_edit, self._month_cb)

    def _build(self) -> None:
        from tahmeed.ui.widgets.feed_ribbon_toolbar import FeedRibbonToolbar

        self.setStyleSheet(f"background:{_BG};")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(16, 12, 16, 12)
        vl.setSpacing(8)

        # QB info card
        self._info_card, self._summary_lbl = _ins_info_card(
            "COMESA Covers", "mdi.certificate"
        )
        vl.addWidget(self._info_card)

        self._ribbon = FeedRibbonToolbar(
            import_label="Import",
            import_tip="Import COMESA covers spreadsheet",
            show_template=False,
        )
        self._wire_feed_ribbon()
        vl.addWidget(self._ribbon)

        self._tabs = _SegmentTabBar(["All Entries", "Skipped"], stretch=False)
        chrome, self._chrome_filters = _make_feed_chrome_bar(self._tabs)
        vl.addWidget(chrome)

        self._build_filter_controls()

        self._main_stack = QStackedWidget()
        self._main_stack.setStyleSheet("background:transparent;")

        entries_host = QWidget()
        entries_host.setStyleSheet("background:transparent;")
        evl = QVBoxLayout(entries_host)
        evl.setContentsMargins(0, 0, 0, 0)
        evl.setSpacing(8)

        # Table card
        card = QFrame()
        card.setStyleSheet(
            f"QFrame{{background:{_WHITE};border:1px solid {_BORDER};"
            "border-radius:6px;}"
        )
        cl = QVBoxLayout(card)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)

        self._table = _ins_make_table(_COMESA_HEADERS)
        self._sort_state = wire_feed_table_sort(
            self._table, COMESA_SORT,
            default_field="month", default_asc=True,
            on_sort_changed=lambda _f, _a: self._go_page(1),
        )
        _bind_feed_columns(self._table, "comesa")
        cl.addWidget(self._table, 1)

        self._totals_bar = _InsTotalsBar([
            ("premium", "TOTAL PREMIUM", "TSh "),
            ("records", "RECORDS", ""),
        ])
        cl.addWidget(self._totals_bar)
        evl.addWidget(card, 1)

        self._pager = _PaginationBar()
        self._pager.page_changed.connect(self._go_page)
        self._pager.size_changed.connect(self._on_page_size)
        evl.addWidget(self._pager)

        self._main_stack.addWidget(entries_host)

        from tahmeed.ui.accountant.skipped_trucks_tab import SkippedTrucksTab
        self._skipped = SkippedTrucksTab("comesa")
        _bind_skipped_segment_badge(
            self._tabs, 1, self._skipped, feed_key="comesa"
        )
        self._main_stack.addWidget(self._skipped)

        self._tabs.tab_changed.connect(self._on_main_tab)
        vl.addWidget(self._main_stack, 1)
        self._sync_chrome_for_tab(0)

    def _on_main_tab(self, idx: int) -> None:
        self._main_stack.setCurrentIndex(idx)
        self._sync_chrome_for_tab(idx)
        if idx == 1:
            self._skipped.refresh()

    def refresh(self) -> None:
        asyncio.ensure_future(self._load())
        if hasattr(self, "_skipped") and self._main_stack.currentIndex() == 1:
            self._skipped.refresh()

    async def _load(self) -> None:
        from tahmeed.services import accountant_service as svc
        self._begin_feed_loading("Loading COMESA records…")
        try:
            skip = (self._page - 1) * self._page_size
            recs, total, totals = await asyncio.gather(
                svc.get_insurance_feed(
                    "comesa", self._search, self._month, "",
                    self._page_size, skip, **sort_kw(self._sort_state),
                ),
                svc.count_insurance_feed("comesa", self._search, self._month),
                svc.get_insurance_totals("comesa", self._month),
            )
            self._total = total
            self._fill_table(recs)
            self._pager.set_total(total, self._page_size, self._page)

            prem = totals.get("premium", 0.0)
            self._totals_bar.set_value("premium", prem)
            self._totals_bar.set_text("records", f"{total:,}")
            self._summary_lbl.setText(
                f"{total:,} records  ·  Total Premium: TSh {prem:,.0f}"
            )

        finally:
            self._end_feed_loading()

    def _fill_table(self, recs: List[dict]) -> None:
        t   = self._table
        off = (self._page - 1) * self._page_size
        t.setRowCount(0)
        for idx, rec in enumerate(recs, off + 1):
            r = t.rowCount()
            t.insertRow(r)
            t.setItem(r, 0, _cell(str(idx),
                                   Qt.AlignCenter | Qt.AlignVCenter))
            t.setItem(r, 1, _cell(rec.get("name", "")))
            t.setItem(r, 2, _cell(rec.get("card_no", ""), mono=True))
            t.setItem(r, 3, _cell(rec.get("valid_from", "")))
            t.setItem(r, 4, _cell(rec.get("valid_to", "")))
            t.setItem(r, 5, _cell(rec.get("truck_reg", ""), mono=True))
            prem = rec.get("premium", 0.0)
            t.setItem(r, 6, _cell(
                _fmt_num(prem, decimals=0) if prem else "—",
                Qt.AlignRight | Qt.AlignVCenter, mono=True,
            ))
            t.setItem(r, 7, _cell(rec.get("month", ""),
                                   Qt.AlignCenter | Qt.AlignVCenter))
            _finish_table_row(t, r)

    def _do_import(self) -> None:
        dlg = _InsuranceImportDialog(
            "comesa", _read_comesa_rows,
            _COMESA_PREVIEW_HEADERS, _COMESA_PREVIEW_KEYS,
            parent=self,
        )
        dlg.imported.connect(self._on_imported)
        dlg.exec()

    def _on_imported(self, n: int) -> None:
        skipped = int(getattr(self.sender(), "_last_skipped", 0) or 0)
        msg = f"Imported {n:,} new records."
        if skipped:
            msg += f"\n{skipped:,} parked in Skipped for follow-up."
        QMessageBox.information(self, "Import Complete", msg)
        self.refresh()
        if skipped:
            self._tabs.set_index(1)
            self._skipped.refresh()

    def _clear_filters(self) -> None:
        self._search = ""
        self._month = ""
        self._search_edit.blockSignals(True)
        self._search_edit.clear()
        self._search_edit.blockSignals(False)
        self._month_cb.blockSignals(True)
        self._month_cb.setCurrentIndex(0)
        self._month_cb.blockSignals(False)
        reset_feed_sort(self._sort_state)
        self._go_page(1)

    def _on_search(self, text: str) -> None:
        self._search = text
        self._page   = 1
        asyncio.ensure_future(self._load())

    def _on_month(self) -> None:
        self._month = self._month_cb.currentData() or ""
        self._page  = 1
        asyncio.ensure_future(self._load())

    def _go_page(self, page: int) -> None:
        self._page = page
        asyncio.ensure_future(self._load())

    def _on_page_size(self, size: int) -> None:
        self._page_size = size
        self._page      = 1
        asyncio.ensure_future(self._load())


# ═══════════════════════════════════════════════════════════════════════════════
#  Third Party Covers
# ═══════════════════════════════════════════════════════════════════════════════

_TP_HEADERS         = ["S/NO", "NAME", "REG. NO.", "PREMIUM",
                        "VAT 18%", "TOTAL PREMIUM", "MONTH", "STATUS"]
_TP_PREVIEW_HEADERS = ["NAME", "REG. NO.", "PREMIUM", "VAT 18%",
                        "TOTAL PREMIUM", "MONTH", "STATUS"]
_TP_PREVIEW_KEYS    = ["name", "reg_no", "premium", "vat",
                        "total_premium", "month", "status"]

_STATUS_COLORS = {
    "PAID":   (_GREEN, _GREEN_L),
    "UNPAID": (_AMBER, _AMBER_L),
}


class ThirdPartyWidget(_FeedRibbonPageMixin, _LiftedFiltersMixin, _FeedExportMixin, QWidget):
    """Third Party Covers: info card + QB-style ribbon + filters left / tabs right."""

    _export_title = "Third Party Covers"
    _export_filename = "ThirdParty_Covers"
    _export_headers = _TP_PREVIEW_HEADERS
    _export_row_fn = staticmethod(_third_party_export_row)
    _export_svc = "get_insurance_feed"
    _export_kind = "insurance"
    _export_feed = "third_party"

    _ribbon_filter_tab_indexes = {0}

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._page      = 1
        self._page_size = 50
        self._total     = 0
        self._search    = ""
        self._month     = ""
        self._status    = ""
        # Dashboard shows this shell first, then schedule_call(refresh) so the
        # tab switch is instant — do not load data inside __init__.
        self._build()

    def _ribbon_page(self, idx: int):
        # The All Entries list lives on this widget itself.
        return self if idx == 0 else self._main_stack.widget(idx)

    def _build_filter_controls(self) -> None:
        """Create filter widgets for the chrome bar (not laid out in the page)."""
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Search reg. no., name…")
        self._search_edit.setMinimumWidth(200)
        self._search_edit.setMaximumWidth(280)
        self._search_edit.setStyleSheet(_input_ss())
        self._search_edit.textChanged.connect(self._on_search)

        self._month_cb = QComboBox()
        for m in _INS_MONTHS:
            self._month_cb.addItem(m, "" if m == "All Months" else m)
        self._month_cb.setFixedWidth(155)
        self._month_cb.setStyleSheet(_input_ss())
        self._month_cb.currentIndexChanged.connect(self._on_month)

        self._status_cb = QComboBox()
        for label, val in [("All Status", ""), ("PAID", "PAID"),
                            ("UNPAID", "UNPAID")]:
            self._status_cb.addItem(label, val)
        self._status_cb.setFixedWidth(120)
        self._status_cb.setStyleSheet(_input_ss())
        self._status_cb.currentIndexChanged.connect(self._on_status)
        self._register_chrome_filters(
            self._search_edit, self._month_cb, self._status_cb,
        )

    def _build(self) -> None:
        from tahmeed.ui.widgets.feed_ribbon_toolbar import FeedRibbonToolbar

        self.setStyleSheet(f"background:{_BG};")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(16, 12, 16, 12)
        vl.setSpacing(8)

        # QB info card
        self._info_card, self._summary_lbl = _ins_info_card(
            "Third Party Covers", "mdi.shield-account"
        )
        vl.addWidget(self._info_card)

        self._ribbon = FeedRibbonToolbar(
            import_label="Import",
            import_tip="Import Third Party covers spreadsheet",
            show_template=False,
        )
        self._wire_feed_ribbon()
        vl.addWidget(self._ribbon)

        self._tabs = _SegmentTabBar(["All Entries", "Skipped"], stretch=False)
        chrome, self._chrome_filters = _make_feed_chrome_bar(self._tabs)
        vl.addWidget(chrome)

        self._build_filter_controls()

        self._main_stack = QStackedWidget()
        self._main_stack.setStyleSheet("background:transparent;")

        entries_host = QWidget()
        entries_host.setStyleSheet("background:transparent;")
        evl = QVBoxLayout(entries_host)
        evl.setContentsMargins(0, 0, 0, 0)
        evl.setSpacing(8)

        # Table card
        card = QFrame()
        card.setStyleSheet(
            f"QFrame{{background:{_WHITE};border:1px solid {_BORDER};"
            "border-radius:6px;}"
        )
        cl = QVBoxLayout(card)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)

        self._table = _ins_make_table(_TP_HEADERS)
        self._sort_state = wire_feed_table_sort(
            self._table, THIRD_PARTY_SORT,
            default_field="month", default_asc=True,
            on_sort_changed=lambda _f, _a: self._go_page(1),
        )
        _bind_feed_columns(self._table, "third_party")
        cl.addWidget(self._table, 1)

        self._totals_bar = _InsTotalsBar([
            ("premium", "PREMIUM",      "TSh "),
            ("vat",     "VAT 18%",      "TSh "),
            ("total",   "TOTAL",        "TSh "),
            ("records", "RECORDS",      ""),
        ])
        cl.addWidget(self._totals_bar)
        evl.addWidget(card, 1)

        self._pager = _PaginationBar()
        self._pager.page_changed.connect(self._go_page)
        self._pager.size_changed.connect(self._on_page_size)
        evl.addWidget(self._pager)

        self._main_stack.addWidget(entries_host)

        from tahmeed.ui.accountant.skipped_trucks_tab import SkippedTrucksTab
        self._skipped = SkippedTrucksTab("third_party")
        _bind_skipped_segment_badge(
            self._tabs, 1, self._skipped, feed_key="third_party"
        )
        self._main_stack.addWidget(self._skipped)

        self._tabs.tab_changed.connect(self._on_main_tab)
        vl.addWidget(self._main_stack, 1)
        self._sync_chrome_for_tab(0)

    def _on_main_tab(self, idx: int) -> None:
        self._main_stack.setCurrentIndex(idx)
        self._sync_chrome_for_tab(idx)
        if idx == 1:
            self._skipped.refresh()

    def refresh(self) -> None:
        asyncio.ensure_future(self._load())
        if hasattr(self, "_skipped") and self._main_stack.currentIndex() == 1:
            self._skipped.refresh()

    async def _load(self) -> None:
        from tahmeed.services import accountant_service as svc
        self._begin_feed_loading("Loading third-party records…")
        try:
            skip = (self._page - 1) * self._page_size
            recs, total, totals = await asyncio.gather(
                svc.get_insurance_feed(
                    "third_party", self._search, self._month, self._status,
                    self._page_size, skip, **sort_kw(self._sort_state),
                ),
                svc.count_insurance_feed(
                    "third_party", self._search, self._month, self._status
                ),
                svc.get_insurance_totals(
                    "third_party", self._month, self._status
                ),
            )
            self._total = total
            self._fill_table(recs)
            self._pager.set_total(total, self._page_size, self._page)

            prem = totals.get("premium", 0.0)
            vat  = totals.get("vat",     0.0)
            tot  = totals.get("total_premium", 0.0)
            self._totals_bar.set_value("premium", prem)
            self._totals_bar.set_value("vat",     vat)
            self._totals_bar.set_value("total",   tot)
            self._totals_bar.set_text("records",  f"{total:,}")
            self._summary_lbl.setText(
                f"{total:,} records  ·  Premium: TSh {prem:,.0f}"
                f"  ·  Total inc. VAT: TSh {tot:,.0f}"
            )

        finally:
            self._end_feed_loading()

    def _fill_table(self, recs: List[dict]) -> None:
        t   = self._table
        off = (self._page - 1) * self._page_size
        t.setRowCount(0)
        for idx, rec in enumerate(recs, off + 1):
            r = t.rowCount()
            t.insertRow(r)
            t.setItem(r, 0, _cell(str(idx),
                                   Qt.AlignCenter | Qt.AlignVCenter))
            t.setItem(r, 1, _cell(rec.get("name", "")))
            t.setItem(r, 2, _cell(rec.get("reg_no", ""), mono=True))
            prem = rec.get("premium", 0.0)
            vat  = rec.get("vat",     0.0)
            tot  = rec.get("total_premium", 0.0)
            t.setItem(r, 3, _cell(
                _fmt_num(prem, decimals=0) if prem else "—",
                Qt.AlignRight | Qt.AlignVCenter, mono=True,
            ))
            t.setItem(r, 4, _cell(
                _fmt_num(vat, decimals=0) if vat else "—",
                Qt.AlignRight | Qt.AlignVCenter, mono=True,
            ))
            t.setItem(r, 5, _cell(
                _fmt_num(tot, decimals=0) if tot else "—",
                Qt.AlignRight | Qt.AlignVCenter, mono=True,
            ))
            t.setItem(r, 6, _cell(rec.get("month", ""),
                                   Qt.AlignCenter | Qt.AlignVCenter))

            status = rec.get("status", "")
            s_item = _cell(status, Qt.AlignCenter | Qt.AlignVCenter)
            if status in _STATUS_COLORS:
                fg, bg = _STATUS_COLORS[status]
                s_item.setForeground(QColor(fg))
                s_item.setBackground(QColor(bg))
            t.setItem(r, 7, s_item)
            _finish_table_row(t, r)
            if status in _STATUS_COLORS:
                fg, bg = _STATUS_COLORS[status]
                item = t.item(r, 7)
                if item:
                    item.setForeground(QColor(fg))
                    item.setBackground(QColor(bg))

    def _do_import(self) -> None:
        dlg = _InsuranceImportDialog(
            "third_party", _read_third_party_rows,
            _TP_PREVIEW_HEADERS, _TP_PREVIEW_KEYS,
            parent=self,
        )
        dlg.imported.connect(self._on_imported)
        dlg.exec()

    def _on_imported(self, n: int) -> None:
        skipped = int(getattr(self.sender(), "_last_skipped", 0) or 0)
        msg = f"Imported {n:,} new records."
        if skipped:
            msg += f"\n{skipped:,} parked in Skipped for follow-up."
        QMessageBox.information(self, "Import Complete", msg)
        self.refresh()
        if skipped:
            self._tabs.set_index(1)
            self._skipped.refresh()

    def _clear_filters(self) -> None:
        self._search = ""
        self._month = ""
        self._status = ""
        self._search_edit.blockSignals(True)
        self._search_edit.clear()
        self._search_edit.blockSignals(False)
        self._month_cb.blockSignals(True)
        self._month_cb.setCurrentIndex(0)
        self._month_cb.blockSignals(False)
        self._status_cb.blockSignals(True)
        self._status_cb.setCurrentIndex(0)
        self._status_cb.blockSignals(False)
        reset_feed_sort(self._sort_state)
        self._go_page(1)

    def _on_search(self, text: str) -> None:
        self._search = text
        self._page   = 1
        asyncio.ensure_future(self._load())

    def _on_month(self) -> None:
        self._month = self._month_cb.currentData() or ""
        self._page  = 1
        asyncio.ensure_future(self._load())

    def _on_status(self) -> None:
        self._status = self._status_cb.currentData() or ""
        self._page   = 1
        asyncio.ensure_future(self._load())

    def _go_page(self, page: int) -> None:
        self._page = page
        asyncio.ensure_future(self._load())

    def _on_page_size(self, size: int) -> None:
        self._page_size = size
        self._page      = 1
        asyncio.ensure_future(self._load())


# ═══════════════════════════════════════════════════════════════════════════════
#  RahnTech — Transacted Devices import
# ═══════════════════════════════════════════════════════════════════════════════

_RAHNTECH_HEADERS = [
    "S/N", "SALES DATE", "TRIP NUMBER", "DEVICE NUMBER",
    "TRUCK NUMBER", "DRIVER NAME", "DO",
]
_RAHNTECH_TEMPLATE_TITLE = "RahnTech — Transacted Devices"
_RAHNTECH_TEMPLATE_FILENAME = "RahnTech_Import_Template.xlsx"
_RAHNTECH_BROWSE_HEADERS = upload_browse_headers([
    "UPLOAD DATE", "FILE NAME", "RECORDS", "DATE RANGE",
])
_RAHNTECH_COL_MAP = {
    "sn":            ["s/n", "sn", "#"],
    "sales_date":    ["sales date", "date", "transaction date"],
    "trip_number":   ["trip number", "trip no", "trip"],
    "device_number": ["device number", "device no", "device"],
    "truck_number":  ["truck number", "truck no", "truck"],
    "driver_name":   ["driver name", "driver"],
    "do_number":     ["do", "do number", "delivery order"],
}


def _read_rahntech_rows(path: str) -> Tuple[List[str], List[List[Any]]]:
    """RahnTech xlsx: row 0 is a title banner; row 1 holds the real headers."""
    p = Path(path)
    if p.suffix.lower() in (".xlsx", ".xls") and _HAS_OPENPYXL:
        wb = openpyxl.load_workbook(path, data_only=True)
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
        if len(rows) < 2:
            return [], []
        headers = [str(c) if c is not None else "" for c in rows[1]]
        data = [
            [str(c) if c is not None else "" for c in r]
            for r in rows[2:]
            if any(c is not None for c in r)
        ]
        return headers, data
    return _read_file_rows(path)


class _RahnTechImportDialog(ImportDialog):
    """ImportDialog that uses the RahnTech-specific row reader (skips title row)."""

    def _on_file(self, path: str) -> None:
        self._source_filename = Path(path).name
        try:
            self._set_busy(f"Reading {self._source_filename}…")
            headers, rows = _read_rahntech_rows(path)
        except Exception as exc:
            self._clear_busy()
            self._stats_lbl.setText(f"Error reading file: {exc}")
            return

        self._raw_headers = headers
        hdr_lower = {h.strip().lower(): i for i, h in enumerate(headers)}

        def _find(candidates: List[str]) -> Optional[int]:
            for c in candidates:
                idx = hdr_lower.get(c.lower())
                if idx is not None:
                    return idx
            return None

        field_idxs: Dict[str, Optional[int]] = {
            key: _find(cands) for key, cands in self._col_map.items()
        }

        records: List[dict] = []
        for row in rows:
            rec: dict = {
                "_raw": row,
                "feed_type":       self._feed_type,
                "upload_id":       self._upload_id,
                "source_filename": self._source_filename,
            }
            for key, idx in field_idxs.items():
                rec[key] = str(row[idx]).strip() if (idx is not None and idx < len(row)) else ""
            records.append(rec)

        self._all_rows = records
        dedup_vals = [r.get(self._dedup_key, "") for r in records if r.get(self._dedup_key)]
        asyncio.ensure_future(self._check_dupes(records, dedup_vals))


def _rahntech_fill_row(t: QTableWidget, r: int, rec: dict) -> None:
    t.setItem(r, 0, _cell(rec.get("sn", "")))
    t.setItem(r, 1, _cell(rec.get("sales_date", "")))
    t.setItem(r, 2, _cell(rec.get("trip_number", "")))
    t.setItem(r, 3, _cell(rec.get("device_number", "")))
    t.setItem(r, 4, _cell(rec.get("truck_number", "")))
    t.setItem(r, 5, _cell(rec.get("driver_name", "")))
    t.setItem(r, 6, _cell(rec.get("do_number", "")))
    _finish_table_row(t, r)


class _RahnTechAllEntries(_LiftedFiltersMixin, _FeedExportMixin, QWidget):
    _export_title = "RahnTech"
    _export_filename = "RahnTech"
    _export_headers = _RAHNTECH_HEADERS
    _export_row_fn = staticmethod(_rahntech_export_row)
    _export_svc = "get_rahntech_all_records"

    """Flat, filterable list of every RahnTech record with infinite scroll.

    Filter controls live in the feed chrome bar; table only here (no totals).
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._search = ""
        self._year = 0
        self._month = 0
        self._loaded = 0
        self._total = 0
        self._loading = False
        self._build()

    def _build_filter_controls(self) -> None:
        """Create filter widgets for the parent chrome bar (not laid out here)."""
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Search truck, driver, trip, device…")
        self._search_edit.setMinimumWidth(220)
        self._search_edit.setMaximumWidth(320)
        self._search_edit.setStyleSheet(_input_ss())
        self._search_edit.textChanged.connect(self._on_search)

        self._year_cb = QComboBox()
        self._year_cb.addItem("All Years", 0)
        self._year_cb.setFixedWidth(110)
        self._year_cb.setStyleSheet(_input_ss())
        self._year_cb.currentIndexChanged.connect(self._on_year)

        self._month_cb = QComboBox()
        for label, val in _TOLL_MONTHS:
            self._month_cb.addItem(label, val)
        self._month_cb.setFixedWidth(130)
        self._month_cb.setStyleSheet(_input_ss())
        self._month_cb.setEnabled(False)
        self._month_cb.currentIndexChanged.connect(self._on_month)

        self._date_host = QWidget()
        self._date_host.setStyleSheet("background:transparent;")
        date_hl = QHBoxLayout(self._date_host)
        date_hl.setContentsMargins(0, 0, 0, 0)
        date_hl.setSpacing(8)
        self._from_date, self._to_date = add_from_to_editors(
            date_hl, self._reset_and_load, input_ss=_input_ss(), lbl_factory=_lbl,
            optional=True,
        )
        self._register_chrome_filters(
            self._search_edit, self._year_cb, self._month_cb, self._date_host,
        )

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        self._build_filter_controls()
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(6)

        self._table = _make_table(_RAHNTECH_HEADERS)
        self._table.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self._sort_state = wire_feed_table_sort(
            self._table, RAHNTECH_SORT,
            default_field="transaction_date", default_asc=False,
            on_sort_changed=_feed_sort_reload(self),
        )
        _bind_feed_columns(self._table, "rahntech")
        vl.addWidget(self._table, 1)

        self._status_lbl = _lbl("", size=11, color=_TM)
        self._status_lbl.setAlignment(Qt.AlignCenter)
        vl.addWidget(self._status_lbl)

    def refresh(self) -> None:
        asyncio.ensure_future(self._reload_years_and_data())

    async def _reload_years_and_data(self) -> None:
        from tahmeed.services import accountant_service as svc
        # Overlay before the years query so the tab never looks idle/blank.
        self._begin_feed_loading()
        try:
            years = await svc.get_rahntech_available_years()
        except Exception:
            years = []
        self._year = _populate_year_combo(self._year_cb, years, self._year)
        if self._year <= 0:
            self._month = 0
            self._month_cb.blockSignals(True)
            self._month_cb.setCurrentIndex(0)
            self._month_cb.setEnabled(False)
            self._month_cb.blockSignals(False)
        self._reset_and_load()

    def _effective_month(self) -> int:
        return self._month if self._year > 0 else 0

    def _reset_and_load(self) -> None:
        self._loaded = 0
        self._total = 0
        self._table.setRowCount(0)
        asyncio.ensure_future(self._load_initial())

    def _update_status(self) -> None:
        if self._loading:
            suffix = "  •  Loading…"
        elif self._loaded >= self._total:
            suffix = ""
        else:
            suffix = "  •  Scroll down for more"
        self._status_lbl.setText(f"Showing {self._loaded:,} of {self._total:,}{suffix}")

    async def _load_initial(self) -> None:
        if self._loading:
            return
        self._loading = True
        self._begin_feed_loading()
        self._update_status()
        try:
            from tahmeed.services import accountant_service as svc
            month = self._effective_month()
            try:
                recs, total = await asyncio.gather(
                    svc.get_rahntech_all_records(self._search, self._year, month, limit=_SCROLL_CHUNK, skip=0, **self._date_kw(), **sort_kw(self._sort_state)),
                    svc.count_rahntech_all_records(self._search, self._year, month, **self._date_kw()),
                )
            except Exception:
                self._status_lbl.setText("Failed to load records.")
                return
            self._total = total
            self._append_rows(recs)
            self._loaded = len(recs)
            self._update_status()

        finally:
            self._loading = False
            self._end_feed_loading()

    async def _load_more(self) -> None:
        if self._loading or self._loaded >= self._total:
            return
        self._loading = True
        self._update_status()
        from tahmeed.services import accountant_service as svc
        month = self._effective_month()
        try:
            recs = await svc.get_rahntech_all_records(
                self._search, self._year, month,
                limit=_SCROLL_CHUNK, skip=self._loaded, **self._date_kw(), **sort_kw(self._sort_state),
            )
        except Exception:
            self._loading = False
            self._update_status()
            return
        if recs:
            self._append_rows(recs)
            self._loaded += len(recs)
        self._loading = False
        self._update_status()

    def _append_rows(self, recs: List[dict]) -> None:
        for rec in recs:
            r = self._table.rowCount()
            self._table.insertRow(r)
            _rahntech_fill_row(self._table, r, rec)

    def _on_scroll(self, value: int) -> None:
        bar = self._table.verticalScrollBar()
        if bar.maximum() <= 0:
            return
        if value >= bar.maximum() - 24:
            asyncio.ensure_future(self._load_more())

    def _on_search(self, text: str) -> None:
        self._search = text
        self._reset_and_load()

    def _date_kw(self) -> dict:
        if not hasattr(self, "_from_date"):
            return {}
        df, dt = read_from_to(self._from_date, self._to_date, optional=True)
        return {"date_from": df, "date_to": dt}

    def _on_year(self, _idx: int) -> None:
        self._year = int(self._year_cb.currentData() or 0)
        has_year = self._year > 0
        self._month_cb.setEnabled(has_year)
        if not has_year:
            self._month_cb.blockSignals(True)
            self._month_cb.setCurrentIndex(0)
            self._month_cb.blockSignals(False)
            self._month = 0
        if hasattr(self, "_from_date"):
            sync_from_to(
                self._from_date, self._to_date, self._year, self._month, optional=True,
            )
        self._reset_and_load()

    def _on_month(self, _idx: int) -> None:
        self._month = int(self._month_cb.currentData() or 0)
        if hasattr(self, "_from_date"):
            sync_from_to(
                self._from_date, self._to_date, self._year, self._month, optional=True,
            )
        self._reset_and_load()

    def _clear_filters(self) -> None:
        self._year, self._month = clear_list_filters(
            search_edit=self._search_edit,
            year_cb=self._year_cb,
            month_cb=self._month_cb,
            from_edit=self._from_date,
            to_edit=self._to_date,
        )
        reset_feed_sort(self._sort_state)
        self._reset_and_load()


class _RahnTechUploadBrowse(_UploadBrowseChromeMixin, QWidget):
    """Table of every RahnTech import batch. Clicking a row drills into it."""

    upload_clicked = Signal(object)
    delete_clicked = Signal(object)
    bulk_delete_clicked = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._uploads: List[dict] = []
        self._build()

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)

        self._park_browse_totals(_TotalsBar([("count", "Total records: ")], chrome=True))

        self._table = _make_table(_RAHNTECH_BROWSE_HEADERS)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.setColumnWidth(1, 160)
        self._table.setColumnWidth(2, 260)
        self._table.setColumnWidth(3, 80)
        self._table.setStyleSheet(_table_style())
        _bind_feed_columns(self._table, "rahntech_browse_act")
        self._finish_upload_browse_columns()
        self._table.setCursor(Qt.PointingHandCursor)
        self._table.cellClicked.connect(self._on_browse_cell_clicked)
        self._table.setContextMenuPolicy(Qt.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._on_menu)
        self._add_upload_browse_toolbar(vl)
        vl.addWidget(self._table, 1)

        hint = _lbl(
            "Click a row to open it · use Action or ribbon Delete to trash uploads.",
            size=11, color=_TM,
        )
        hint.setAlignment(Qt.AlignCenter)
        vl.addWidget(hint)

    def refresh(self) -> None:
        asyncio.ensure_future(self._load())

    async def _load(self) -> None:
        from tahmeed.services import accountant_service as svc
        _show_widget_loading(self, "Loading RahnTech uploads…")
        try:
            uploads = await svc.get_rahntech_uploads()
            self._uploads = uploads
            self._fill(uploads)

        finally:
            _hide_widget_loading(self)

    def _fill(self, uploads: List[dict]) -> None:
        t = self._table
        t.setRowCount(0)
        total_recs = 0
        for up in uploads:
            r = t.rowCount()
            t.insertRow(r)
            import_dt = up.get("import_date")
            date_str = (
                import_dt.strftime("%d %b %Y  %H:%M")
                if isinstance(import_dt, datetime)
                else (str(import_dt) if import_dt else "—")
            )
            count = int(up.get("record_count", 0))
            min_d = str(up.get("min_sales_date", "") or "").strip()
            max_d = str(up.get("max_sales_date", "") or "").strip()
            date_range = f"{min_d[:10]} — {max_d[:10]}" if min_d else "—"

            t.setItem(r, 1, _cell(date_str))
            t.setItem(r, 2, _cell(up.get("source_filename") or "Unknown"))
            t.setItem(r, 3, _cell(f"{count:,}", align=Qt.AlignCenter | Qt.AlignVCenter))
            t.setItem(r, 4, _cell(date_range))
            self._put_upload_row_chrome(r)
            _finish_table_row(t, r)
            total_recs += count

        self._totals.set_total("count", total_recs, "")
        self._sync_bulk_delete_btn()

    def _on_menu(self, pos) -> None:
        row = self._table.rowAt(pos.y())
        if not (0 <= row < len(self._uploads)):
            return
        menu = apply_light_menu(QMenu(self))
        act = menu.addAction("Delete this upload")
        if menu.exec(self._table.viewport().mapToGlobal(pos)) == act:
            self.delete_clicked.emit(self._uploads[row])


class _RahnTechUploadDetail(_UploadDetailChromeMixin, _FeedExportMixin, QWidget):
    _export_title = "RahnTech Upload"
    _export_filename = "RahnTech_Upload"
    _export_headers = _RAHNTECH_HEADERS
    _export_row_fn = staticmethod(_rahntech_export_row)
    _export_svc = "get_rahntech_upload_records"
    _export_kind = "upload"

    """Full record table for a single RahnTech upload batch."""

    back_requested = Signal()
    delete_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._upload_id = ""
        self._upload_doc: dict = {}
        self._search = ""
        self._loaded = 0
        self._total = 0
        self._loading = False
        self._build()

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)

        self._add_upload_detail_nav(vl)
        self._add_upload_detail_filter_row(
            vl,
            placeholder="Search truck, driver, trip, device…",
            on_search=self._on_search,
        )

        self._table = _make_table(_RAHNTECH_HEADERS)
        self._table.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self._sort_state = wire_feed_table_sort(
            self._table, RAHNTECH_SORT,
            default_field="transaction_date", default_asc=False,
            on_sort_changed=_feed_sort_reload(self),
        )
        _bind_feed_columns(self._table, "rahntech")
        vl.addWidget(self._table, 1)

        self._totals = _TotalsBar([("count", "Records: ")])
        vl.addWidget(self._totals)

        self._status_lbl = _lbl("", size=11, color=_TM)
        self._status_lbl.setAlignment(Qt.AlignCenter)
        vl.addWidget(self._status_lbl)

    def load_upload(self, upload_doc: dict) -> None:
        self._upload_doc = upload_doc
        self._upload_id = str(upload_doc.get("_id") or "")
        filename = upload_doc.get("source_filename") or "Unknown file"
        count = int(upload_doc.get("record_count", 0))
        import_dt = upload_doc.get("import_date")
        date_str = (
            import_dt.strftime("%d %b %Y")
            if isinstance(import_dt, datetime) else ""
        )
        self._crumb_lbl.setText(f"Uploads  ›  {filename}")
        self._info_lbl.setText(
            f"{filename}   •   {count:,} records   •   {date_str}"
        )
        self._totals.set_total("count", count, "")

        self._search = ""
        self._search_edit.blockSignals(True)
        self._search_edit.setText("")
        self._search_edit.blockSignals(False)
        self._reset_and_load()

    def _reset_and_load(self) -> None:
        self._loaded = 0
        self._total = 0
        self._table.setRowCount(0)
        asyncio.ensure_future(self._load_initial())

    def _update_status(self) -> None:
        if self._loading:
            suffix = "  •  Loading…"
        elif self._loaded >= self._total:
            suffix = ""
        else:
            suffix = "  •  Scroll down for more"
        self._status_lbl.setText(f"Showing {self._loaded:,} of {self._total:,}{suffix}")

    async def _load_initial(self) -> None:
        from tahmeed.services import accountant_service as svc
        if not self._upload_id or self._loading:
            return
        self._loading = True
        self._begin_feed_loading()
        self._update_status()
        try:
            try:
                recs, total = await asyncio.gather(
                    svc.get_rahntech_upload_records(
                        self._upload_id, self._search, _SCROLL_CHUNK, 0,
                        **sort_kw(self._sort_state),
                    ),
                    svc.count_rahntech_upload_records(self._upload_id, self._search),
                )
            except Exception:
                self._status_lbl.setText("Failed to load records.")
                return
            self._total = total
            self._append_rows(recs)
            self._loaded = len(recs)
            self._totals.set_total("count", total, "")
            self._update_status()

        finally:
            self._loading = False
            self._end_feed_loading()

    async def _load_more(self) -> None:
        from tahmeed.services import accountant_service as svc
        if not self._upload_id or self._loading or self._loaded >= self._total:
            return
        self._loading = True
        self._update_status()
        try:
            recs = await svc.get_rahntech_upload_records(
                self._upload_id, self._search, _SCROLL_CHUNK, self._loaded,
                **sort_kw(self._sort_state),
            )
        except Exception:
            self._loading = False
            self._update_status()
            return
        if recs:
            self._append_rows(recs)
            self._loaded += len(recs)
        self._loading = False
        self._update_status()

    def _append_rows(self, recs: List[dict]) -> None:
        for rec in recs:
            r = self._table.rowCount()
            self._table.insertRow(r)
            _rahntech_fill_row(self._table, r, rec)

    def _on_search(self, text: str) -> None:
        self._search = text
        self._reset_and_load()

    def _on_scroll(self, value: int) -> None:
        bar = self._table.verticalScrollBar()
        if bar.maximum() <= 0:
            return
        if value >= bar.maximum() - 24:
            asyncio.ensure_future(self._load_more())


class RahnTechWidget(_FeedRibbonPageMixin, QWidget):
    """
    RahnTech main page — browse uploads then drill into per-record detail.

    Chrome: title + QB-style ribbon + filters left / tabs right.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # Dashboard shows this shell first, then schedule_call(refresh) so the
        # tab switch is instant — do not load data inside __init__.
        self._build()

    def _build(self) -> None:
        from tahmeed.ui.widgets.feed_ribbon_toolbar import FeedRibbonToolbar

        self.setStyleSheet(f"background:{_BG};")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(16, 12, 16, 12)
        vl.setSpacing(8)

        vl.addWidget(_PageHeader("RahnTech", "mdi.devices"))

        self._ribbon = FeedRibbonToolbar(
            import_label="Import Transacted\nDevices",
            import_tip="Import RahnTech transacted devices spreadsheet",
        )
        self._wire_feed_ribbon()
        vl.addWidget(self._ribbon)

        self._tabs = _SegmentTabBar(
            ["All Entries", "Uploads", "Skipped"], stretch=False,
        )
        chrome, self._chrome_filters = _make_feed_chrome_bar(self._tabs)
        vl.addWidget(chrome)

        self._main_stack = QStackedWidget()
        self._main_stack.setStyleSheet("background:transparent;")

        self._all_entries = _RahnTechAllEntries()
        self._main_stack.addWidget(self._all_entries)

        upload_host = QWidget()
        upload_host.setStyleSheet("background:transparent;")
        upload_vl = QVBoxLayout(upload_host)
        upload_vl.setContentsMargins(0, 0, 0, 0)
        upload_vl.setSpacing(0)

        self._upload_stack = QStackedWidget()
        self._upload_stack.setStyleSheet("background:transparent;")

        self._browse = _RahnTechUploadBrowse()
        self._browse.upload_clicked.connect(self._show_detail)
        self._browse.delete_clicked.connect(self._on_delete_upload)
        self._browse.bulk_delete_clicked.connect(self._on_bulk_delete_uploads)
        self._upload_stack.addWidget(self._browse)

        self._detail = _RahnTechUploadDetail()
        self._detail.back_requested.connect(self._show_browse)
        self._detail.delete_requested.connect(self._on_delete_upload)
        self._upload_stack.addWidget(self._detail)

        upload_vl.addWidget(self._upload_stack, 1)
        self._main_stack.addWidget(upload_host)

        from tahmeed.ui.accountant.skipped_trucks_tab import SkippedTrucksTab
        self._skipped = SkippedTrucksTab("rahntech")
        _bind_skipped_segment_badge(
            self._tabs, 2, self._skipped, feed_key="rahntech"
        )
        self._main_stack.addWidget(self._skipped)

        self._tabs.tab_changed.connect(self._on_main_tab)
        vl.addWidget(self._main_stack, 1)
        self._sync_chrome_for_tab(0)

    def _on_main_tab(self, idx: int) -> None:
        self._main_stack.setCurrentIndex(idx)
        self._sync_chrome_for_tab(idx)
        if idx == 1:
            self._show_browse()
        elif idx == 2:
            self._skipped.refresh()

    def refresh(self) -> None:
        # Default pane only — Uploads/Skipped refresh on first visit.
        self._all_entries.refresh()

    def _show_browse(self) -> None:
        self._upload_stack.setCurrentIndex(0)
        self._browse.refresh()
        self._sync_upload_chrome()

    def _show_detail(self, upload_doc: dict) -> None:
        self._tabs.set_index(1, emit=False)
        self._main_stack.setCurrentIndex(1)
        self._upload_stack.setCurrentIndex(1)
        self._detail.load_upload(upload_doc)
        self._sync_upload_chrome()

    def _download_template(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Import Template",
            _RAHNTECH_TEMPLATE_FILENAME,
            "Excel Files (*.xlsx)",
        )
        if not path:
            return
        try:
            _write_xlsx_template(path, _RAHNTECH_TEMPLATE_TITLE, _RAHNTECH_HEADERS)
            QMessageBox.information(
                self, "Template Saved",
                f"Empty template saved to:\n{path}\n\n"
                "Fill in your data using the column headers shown, then import the file.",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Template Error", str(exc))

    def _open_import(self) -> None:
        from tahmeed.services import accountant_service as svc
        dlg = _RahnTechImportDialog(
            feed_type="rahntech",
            dedup_key="trip_number",
            preview_headers=_RAHNTECH_HEADERS,
            col_map=_RAHNTECH_COL_MAP,
            save_fn=svc.save_imported_feed,
            exist_fn=lambda keys: svc.get_existing_feed_keys(keys, "rahntech"),
            parent=self,
        )
        dlg.imported.connect(self._on_imported)
        dlg.exec()

    def _on_imported(self, n: int) -> None:
        skipped = int(getattr(self.sender(), "_last_skipped", 0) or 0)
        msg = f"Imported {n:,} new records."
        if skipped:
            msg += f"\n{skipped:,} parked in Skipped for follow-up."
        QMessageBox.information(self, "Import Complete", msg)
        self._all_entries.refresh()
        self._show_browse()
        if skipped:
            self._tabs.set_index(2)
            self._skipped.refresh()
        else:
            self._tabs.set_index(1)

    def _on_delete_upload(self, upload_doc: dict) -> None:
        from tahmeed.ui.accountant.feed_upload_actions import confirm_move_upload_to_trash
        upload_id = str(upload_doc.get("_id") or "")
        if not upload_id:
            return
        filename = str(upload_doc.get("source_filename") or "Unknown file")
        count = int(upload_doc.get("record_count", 0))
        if not confirm_move_upload_to_trash(self, filename=filename, count=count):
            return
        from tahmeed.ui.async_utils import schedule_coro
        schedule_coro(self._delete_upload(upload_id, filename))

    async def _delete_upload(self, upload_id: str, filename: str = "") -> None:
        from tahmeed.ui.accountant.feed_upload_actions import soft_delete_upload_with_undo
        await soft_delete_upload_with_undo(
            self,
            feed_slug="rahntech",
            upload_id=upload_id,
            filename=filename,
            on_done=lambda: (self._all_entries.refresh(), self._show_browse()),
        )

    def _on_bulk_delete_uploads(self, docs: list) -> None:
        _start_bulk_upload_delete(
            self,
            docs,
            feed_slug="rahntech",
            on_done=lambda: (self._all_entries.refresh(), self._show_browse()),
        )
