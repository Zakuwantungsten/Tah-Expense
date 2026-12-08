"""AccountantDashboard — Reconciliation › SM Burhani.

SM Burhani is an expandable sidebar parent with two sub-tables, each matching
the Excel files the accountant receives from the bonding company:

  RPAScheduleWidget — the "SM BURHANI RPA SCHEDULE" sheet (12 columns, adds
                      ASYCUDA AMOUNT / EXPORTER / DESCRIPTION OF SHIPMENT).
  BondsWidget       — the "SM BURHANI - BONDS" workbook, one tab per border
                      station (Nakonde / Kasumbalesa / Sakania, + Add Station),
                      with a reconciliation summary card.

Both use the upload-browse pattern (list of imports → click → full records),
allow Import (one or more schedule .xlsx files at once, header-row
auto-detected, dedup by PRN + ENTRY REG across files and the server) and
Export (branded .xlsx), and use the same QuickBooks-style striped table as
the rest of the dashboard.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import qtawesome as qta

from PySide6.QtCore import Qt, QSize, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFileDialog, QFormLayout,
    QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu, QMessageBox,
    QPushButton, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

# Reuse the shared primitives / design tokens from the Separate Expenses module
# so SM Burhani looks identical to the rest of the dashboard.
from tahmeed.ui.accountant.separate_expenses import (
    _WHITE, _BG, _BORDER, _BLUE, _BLUE_L, _GREEN, _GREEN_L, _AMBER, _AMBER_L,
    _RED, _RED_L, _T1, _T2, _TM, _HDR_BG,
    _lbl, _btn, _input_ss, _hsep, _make_table, _cell, _fmt_num,
    _DropZone, _hide_import_upload_chrome, _PageHeader, _TotalsBar, _SegmentTabBar,
    _table_style, _finish_table_row, _populate_year_combo, _TOLL_MONTHS, _SCROLL_CHUNK,
    _write_xlsx_template,
    _FeedRibbonPageMixin, _LiftedFiltersMixin,
    _make_feed_chrome_bar,
)
from tahmeed.models.reconciliation import ReconciliationEntry
from tahmeed.services import reconciliation_service as recon_svc
from tahmeed.services.excel_dates import parse_excel_date
from tahmeed.ui.dialog_theme import show_question
from tahmeed.ui.widgets.loading_overlay import hide_widget_loading, show_widget_loading
from tahmeed.ui.widgets.popup_styles import apply_light_menu

try:
    import openpyxl
    _HAS_OPENPYXL = True
except ImportError:
    _HAS_OPENPYXL = False


# ═══════════════════════════════════════════════════════════════════════════════
#  Column specs   (label, field, width, align, mono)
# ═══════════════════════════════════════════════════════════════════════════════

_BONDS_COLS: List[Tuple[str, str, int, str, bool]] = [
    ("SR",              "sr_no",             44,  "center", False),
    ("STATION",         "station",          110, "left",   False),
    ("SM REF NO",       "sm_ref_no",         100, "left",   False),
    ("PRN NUMBER",      "prn_number",        130, "left",   True),
    ("ENTRY REG NO",    "entry_reg_no",      95,  "left",   False),
    ("T1 NO",           "t1_no",             70,  "left",   False),
    ("T1 DATE",         "t1_date",           95,  "left",   False),
    ("IMPORTER",        "importer",          180, "left",   False),
    ("CONSIGNMENT",     "consignment",       140, "left",   False),
    ("TRUCK & TRAILER", "truck_and_trailer", 165, "left",   False),
    ("CHARGE",          "charge",            80,  "right",  True),
]

_RPA_COLS: List[Tuple[str, str, int, str, bool]] = [
    ("SR",              "sr_no",             44,  "center", False),
    ("STATION",         "station",          110, "left",   False),
    ("SM REF NO",       "sm_ref_no",         100, "left",   False),
    ("PRN",             "prn_number",        130, "left",   True),
    ("REG NO",          "entry_reg_no",      80,  "left",   False),
    ("ASYCUDA",         "asycuda_amount",    95,  "right",  True),
    ("T1 NO",           "t1_no",             70,  "left",   False),
    ("T1 DATE",         "t1_date",           95,  "left",   False),
    ("IMPORTER",        "importer",          165, "left",   False),
    ("EXPORTER",        "exporter",          150, "left",   False),
    ("TRUCK & TRAILER", "truck_and_trailer", 160, "left",   False),
    ("SHIPMENT",        "consignment",       120, "left",   False),
    ("CHARGE",          "charge",            80,  "right",  True),
]

# Header-name candidates per field (case-insensitive substring match).
_BONDS_FIELDS = [
    ("sr_no",             ["sr"]),
    ("sm_ref_no",         ["sm ref"]),
    ("prn_number",        ["prn"]),
    ("entry_reg_no",      ["entry reg", "reg no"]),
    ("t1_no",             ["t1 no", "t1 number"]),
    ("t1_date",           ["t1 date"]),
    ("importer",          ["importer"]),
    ("consignment",       ["consignment", "description"]),
    ("truck_and_trailer", ["truck"]),
    ("charge",            ["charge"]),
]
_RPA_FIELDS = [
    ("sr_no",             ["sr"]),
    ("sm_ref_no",         ["sm ref"]),
    ("prn_number",        ["prn"]),
    ("entry_reg_no",      ["reg no", "entry reg"]),
    ("asycuda_amount",    ["asycuda"]),
    ("t1_no",             ["t1 number", "t1 no"]),
    ("t1_date",           ["t1 date"]),
    ("importer",          ["importer"]),
    ("exporter",          ["exporter"]),
    ("truck_and_trailer", ["truck"]),
    ("consignment",       ["description", "shipment"]),
    ("charge",            ["charge"]),
]


# ═══════════════════════════════════════════════════════════════════════════════
#  Excel parsing
# ═══════════════════════════════════════════════════════════════════════════════

def _norm(v) -> str:
    return str(v).strip().lower() if v is not None else ""


def _is_header_row(row: tuple) -> bool:
    """True for a column-header row (has both an SR cell and a PRN cell)."""
    cells = [_norm(c) for c in row]
    has_sr = any(c == "sr" or c.startswith("sr.") or c.startswith("sr ") for c in cells)
    has_prn = any("prn" in c for c in cells)
    return has_sr and has_prn


def _find_header_row(rows: List[tuple]) -> Optional[int]:
    """First header row index, or None."""
    for i, row in enumerate(rows):
        if _is_header_row(row):
            return i
    return None


def _find_header_indices(rows: List[tuple]) -> List[int]:
    """Every stacked table header on a sheet (Nakonde, then Kasumbalesa, …)."""
    return [i for i, row in enumerate(rows) if _is_header_row(row)]


def _looks_like_section_row(row: tuple) -> bool:
    """Title / schedule banner / totals — not a data row."""
    text = " ".join(str(c).strip() for c in row if c is not None and str(c).strip())
    if not text:
        return True
    low = text.lower()
    if "schedule from" in low:
        return True
    if "tahmeed rpa" in low or "tahmeed bonds" in low or "tahmeed rits" in low:
        return True
    return False


def _map_columns(headers: List[str], fields) -> Dict[str, int]:
    used: set = set()
    colmap: Dict[str, int] = {}
    for field, candidates in fields:
        for cand in candidates:
            idx = next(
                (i for i, h in enumerate(headers)
                 if i not in used and cand in h),
                None,
            )
            if idx is not None:
                colmap[field] = idx
                used.add(idx)
                break
    return colmap


def _find_period(rows: List[tuple], start: int = 0, end: Optional[int] = None) -> str:
    stop = len(rows) if end is None else end
    for row in rows[start:stop]:
        for c in row:
            if c is not None and "schedule from" in str(c).lower():
                return str(c).strip()
    return ""


def _station_from_title_block(rows: List[tuple], header_idx: int, start: int) -> Tuple[str, str]:
    """Station slug/name from the banner above a table header."""
    for i in range(header_idx - 1, start - 1, -1):
        for c in rows[i]:
            if c is None or not str(c).strip():
                continue
            text = str(c).strip()
            if "schedule from" in text.lower():
                break
            word = text.split()[0].split("-")[0].strip()
            if word:
                return recon_svc._slug(word), word.title()
            break
    return "", ""


def _station_from_title(rows: List[tuple]) -> Tuple[str, str]:
    """First non-empty title cell → ('nakonde', 'Nakonde')."""
    return _station_from_title_block(rows, len(rows), 0)


def _to_float(v) -> Optional[float]:
    if v is None or v == "":
        return None
    try:
        return float(str(v).replace(",", "").strip())
    except ValueError:
        return None


def _to_int(v) -> Optional[int]:
    f = _to_float(v)
    return int(f) if f is not None else None


def _to_dt(v) -> Optional[datetime]:
    return parse_excel_date(v)


def _cell_at(row: tuple, idx: Optional[int]) -> object:
    if idx is None or idx >= len(row):
        return None
    return row[idx]


def _parse_recon_sheet_rows(
    rows: List[tuple],
    table: str,
    sheet_title: str = "",
) -> List[ReconciliationEntry]:
    """Parse one worksheet, including stacked RPA tables with their own headers."""
    fields = _RPA_FIELDS if table == "rpa_schedule" else _BONDS_FIELDS
    header_indices = _find_header_indices(rows)
    if not header_indices:
        return []

    entries: List[ReconciliationEntry] = []
    for ti, hidx in enumerate(header_indices):
        next_h = header_indices[ti + 1] if ti + 1 < len(header_indices) else len(rows)
        block_start = 0 if ti == 0 else header_indices[ti - 1] + 1
        headers = [_norm(c) for c in rows[hidx]]
        colmap = _map_columns(headers, fields)
        period = _find_period(rows, block_start, next_h) or _find_period(rows)

        banner = _station_from_title_block(rows, hidx, block_start)[0]
        sheet_slug = recon_svc._slug(sheet_title) if sheet_title else ""
        if table == "bonds":
            station = banner or sheet_slug
        else:
            station = banner or sheet_slug or "nakonde"

        for raw in rows[hidx + 1 : next_h]:
            if _is_header_row(raw) or _looks_like_section_row(raw):
                continue
            prn = str(_cell_at(raw, colmap.get("prn_number")) or "").strip()
            sm_ref = str(_cell_at(raw, colmap.get("sm_ref_no")) or "").strip()
            if not prn and not sm_ref:
                continue
            if _norm(prn) in ("prn", "prn number") or _norm(sm_ref) in ("sm ref no", "sm ref"):
                continue
            truck = str(_cell_at(raw, colmap.get("truck_and_trailer")) or "").strip()
            if "truck" in _norm(truck) and "trailer" in _norm(truck):
                continue
            entries.append(ReconciliationEntry(
                table=table,
                station=station,
                schedule_period=period,
                sr_no=_to_int(_cell_at(raw, colmap.get("sr_no"))),
                sm_ref_no=sm_ref,
                prn_number=prn,
                entry_reg_no=str(_cell_at(raw, colmap.get("entry_reg_no")) or "").strip(),
                t1_no=str(_cell_at(raw, colmap.get("t1_no")) or "").strip(),
                t1_date=_to_dt(_cell_at(raw, colmap.get("t1_date"))),
                importer=str(_cell_at(raw, colmap.get("importer")) or "").strip(),
                consignment=str(_cell_at(raw, colmap.get("consignment")) or "").strip(),
                truck_and_trailer=truck,
                charge=_to_float(_cell_at(raw, colmap.get("charge"))) or 0.0,
                asycuda_amount=_to_float(_cell_at(raw, colmap.get("asycuda_amount"))),
                exporter=str(_cell_at(raw, colmap.get("exporter")) or "").strip(),
            ))
    return entries


def parse_recon_workbook(path: str, table: str) -> List[ReconciliationEntry]:
    """Parse every sheet of an SM Burhani workbook into reconciliation entries.

    For Bonds, each worksheet is usually a border station (tab title), and the
    banner may read ``NAKONDE - TAHMEED RITS``. Both feeds also accept stacked
    tables on one sheet (Nakonde, then Kasumbalesa), each with its own title
    banner and header row.
    """
    if not _HAS_OPENPYXL:
        raise RuntimeError("openpyxl is required to read .xlsx files.")

    wb = openpyxl.load_workbook(path, data_only=True)
    entries: List[ReconciliationEntry] = []
    try:
        for ws in wb.worksheets:
            rows = list(ws.iter_rows(values_only=True))
            entries.extend(_parse_recon_sheet_rows(rows, table, ws.title))
    finally:
        wb.close()
    return entries


def _fmt_recon_value(entry: ReconciliationEntry, field: str) -> str:
    val = getattr(entry, field, None)
    if field == "station":
        return recon_svc.station_display_name(val) if val else "—"
    if field == "sr_no":
        return str(val) if val is not None else "—"
    if field == "t1_date":
        return val.strftime("%d %b %y") if isinstance(val, datetime) else "—"
    if field == "charge":
        return _fmt_num(val, "$ ", 0) if val else "—"
    if field == "asycuda_amount":
        return _fmt_num(val, "", 0) if val else "—"
    return str(val) if val not in (None, "") else "—"


# ═══════════════════════════════════════════════════════════════════════════════
#  Import dialog
# ═══════════════════════════════════════════════════════════════════════════════

_RECON_EXCEL_SUFFIXES = {".xlsx", ".xls"}


def _recon_excel_paths(paths: List[str]) -> List[str]:
    """Keep unique existing Excel paths (order preserved)."""
    out: List[str] = []
    seen: set = set()
    for raw in paths:
        path = str(raw or "").strip()
        if not path:
            continue
        p = Path(path)
        if p.suffix.lower() not in _RECON_EXCEL_SUFFIXES:
            continue
        if not p.is_file():
            continue
        key = str(p.resolve())
        if key in seen:
            continue
        seen.add(key)
        out.append(path)
    return out


class ReconImportDialog(QDialog):
    """Upload one or more SM Burhani schedules, dedup by PRN+ENTRY REG, preview, import."""

    imported = Signal(int)

    def __init__(self, table: str, title: str, cols, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._table = table
        self._cols = cols
        self._entries: List[ReconciliationEntry] = []
        self._new: List[ReconciliationEntry] = []
        self._source_paths: List[str] = []
        self._file_lines: List[str] = []
        self._last_skipped = 0
        self._last_station_summary = ""

        self.setWindowTitle(f"Import — {title}")
        self.setMinimumWidth(720)
        self.setStyleSheet(f"background:{_WHITE};")
        self._build()

    def _build(self) -> None:
        vl = QVBoxLayout(self)
        vl.setSpacing(12)
        vl.setContentsMargins(20, 20, 20, 20)

        self._drop = _DropZone()
        self._drop.files_dropped.connect(self._on_files)
        vl.addWidget(self._drop)

        self._browse_row = QWidget()
        self._browse_row.setStyleSheet("background:transparent;")
        brl = QHBoxLayout(self._browse_row)
        brl.setContentsMargins(0, 0, 0, 0)
        brl.addStretch()
        browse_btn = _btn("Browse Files", "mdi.folder-open-outline", primary=False)
        browse_btn.clicked.connect(self._browse)
        brl.addWidget(browse_btn)
        vl.addWidget(self._browse_row)

        self._stats = _lbl("No files loaded.", size=12, color=_T2)
        self._stats.setWordWrap(True)
        vl.addWidget(self._stats)
        vl.addWidget(_hsep())

        vl.addWidget(_lbl("Preview (first 10 new rows)", size=12, weight=600))
        self._preview = _make_table([c[0] for c in self._cols])
        self._preview.setMinimumHeight(220)
        vl.addWidget(self._preview)

        vl.addWidget(_hsep())
        btn_row = QWidget()
        btn_row.setStyleSheet("background:transparent;")
        bbl = QHBoxLayout(btn_row)
        bbl.setContentsMargins(0, 0, 0, 0)
        bbl.addStretch()
        cancel = _btn("Cancel", primary=False)
        cancel.clicked.connect(self.reject)
        bbl.addWidget(cancel)
        self._import_btn = _btn("Import Records", "mdi.check-circle-outline")
        self._import_btn.setEnabled(False)
        self._import_btn.clicked.connect(self._do_import)
        bbl.addWidget(self._import_btn)
        vl.addWidget(btn_row)

    def _browse(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Open SM Burhani Schedule(s)", "", "Excel Files (*.xlsx *.xls)"
        )
        if paths:
            self._drop.set_paths(paths)
            self._on_files(paths)

    def _on_files(self, paths: List[str]) -> None:
        from tahmeed.ui.async_utils import schedule_coro
        from tahmeed.ui.widgets.upload_busy import UploadBusy

        excel_paths = _recon_excel_paths(list(paths or []))
        self._source_paths = excel_paths
        self._file_lines = []
        self._entries = []
        self._new = []
        self._import_btn.setEnabled(False)
        self._import_btn.setText("Import Records")
        self._preview.setRowCount(0)

        if not excel_paths:
            self._stats.setText("No Excel files selected (.xlsx / .xls).")
            return

        n = len(excel_paths)
        self._stats.setText(f"Reading {n:,} file{'s' if n != 1 else ''}…")
        merged: List[ReconciliationEntry] = []
        file_lines: List[str] = []
        try:
            with UploadBusy(
                self,
                f"Reading {n:,} file{'s' if n != 1 else ''}…",
                title="Import",
            ) as busy:
                for i, path in enumerate(excel_paths, start=1):
                    name = Path(path).name
                    busy.update(
                        f"Reading {name} ({i:,}/{n:,})…",
                        value=i - 1,
                        maximum=n,
                    )
                    try:
                        rows = parse_recon_workbook(path, self._table)
                    except Exception as exc:
                        file_lines.append(f"{name} — error: {exc}")
                        continue
                    if not rows:
                        file_lines.append(f"{name} — no schedule rows")
                        continue
                    for e in rows:
                        e.source_filename = name
                        e._import_path = path  # type: ignore[attr-defined]
                    merged.extend(rows)
                    file_lines.append(f"{name} — {len(rows):,} rows")
                busy.update("Done reading", value=n, maximum=n)
        except Exception as exc:
            self._stats.setText(f"Error reading files: {exc}")
            return

        self._file_lines = file_lines
        self._entries = merged
        if not merged:
            detail = "\n".join(file_lines) if file_lines else ""
            self._stats.setText(
                "No recognizable schedule rows found."
                + (f"\n{detail}" if detail else "")
            )
            return
        # UploadBusy.processEvents can leave a qasync task current (Py 3.14).
        # Defer dupe-check so Import Records is not left disabled forever.
        self._stats.setText("Checking for duplicates…")
        QTimer.singleShot(0, lambda: schedule_coro(self._check_dupes()))

    async def _check_dupes(self) -> None:
        try:
            keys = [e.dedup_key for e in self._entries]
            try:
                existing = await recon_svc.get_existing_recon_keys(keys, self._table)
            except Exception:
                existing = set()

            seen: set = set()
            new: List[ReconciliationEntry] = []
            for e in self._entries:
                k = e.dedup_key
                if k in existing or k in seen:
                    continue
                seen.add(k)
                new.append(e)
            self._new = new

            station_txt = recon_svc.format_station_counts(e.station for e in new)
            dupe = len(self._entries) - len(new)
            n_files = len(self._source_paths) or 1
            files_part = f"{n_files:,} file{'s' if n_files != 1 else ''}"
            station_part = f"  ·  {station_txt}" if station_txt else ""
            if new:
                summary = (
                    f"{files_part} · New records: {len(new):,} · "
                    f"Duplicates (skipped): {dupe:,}{station_part}"
                )
            else:
                summary = (
                    f"{files_part} · No new records to import. "
                    f"Duplicates (skipped): {dupe:,}{station_part}"
                )
            if self._file_lines:
                summary = summary + "\n" + "\n".join(self._file_lines)
            self._stats.setText(summary)
            self._import_btn.setEnabled(bool(new))
            self._import_btn.setText(
                f"Import {len(new):,} Records" if new else "Import Records"
            )
            self._fill_preview(new[:10])
            _hide_import_upload_chrome(self._drop, self._browse_row)
        except Exception as exc:
            self._new = []
            self._import_btn.setEnabled(False)
            self._import_btn.setText("Import Records")
            self._stats.setText(f"Could not finish import check: {exc}")

    def _fill_preview(self, rows: List[ReconciliationEntry]) -> None:
        t = self._preview
        t.setRowCount(0)
        for e in rows:
            r = t.rowCount()
            t.insertRow(r)
            for c, (_, field, _w, align, mono) in enumerate(self._cols):
                flag = {"left": Qt.AlignLeft, "right": Qt.AlignRight,
                        "center": Qt.AlignHCenter}[align] | Qt.AlignVCenter
                t.setItem(r, c, _cell(_fmt_recon_value(e, field), flag, mono=mono))

    def _do_import(self) -> None:
        from tahmeed.ui.async_utils import schedule_coro

        self._import_btn.setEnabled(False)
        self._import_btn.setText("Importing…")
        schedule_coro(self._async_import())

    async def _async_import(self) -> None:
        from tahmeed.ui.accountant.import_truck_gate import run_import_truck_gate

        try:
            # One Uploads row per source file; truck gate runs once on the merge.
            path_to_uid: Dict[str, str] = {}
            docs = []
            for e in self._new:
                path = str(getattr(e, "_import_path", "") or "").strip()
                if not path:
                    path = e.source_filename or "Unknown"
                if path not in path_to_uid:
                    path_to_uid[path] = str(uuid.uuid4())
                e.upload_id = path_to_uid[path]
                if not e.source_filename:
                    e.source_filename = Path(path).name
                docs.append(e.to_doc())

            n_files = len(path_to_uid) or 1
            gate_label = (
                next(iter(path_to_uid))
                if n_files == 1
                else f"{n_files} files"
            )
            if n_files == 1:
                gate_label = Path(gate_label).name
            batch_uid = str(uuid.uuid4())
            gate = await run_import_truck_gate(
                self,
                docs,
                feed_key=self._table,
                upload_id=batch_uid,
                source_filename=gate_label,
                can_add=True,
            )
            if gate.aborted:
                self._import_btn.setEnabled(True)
                self._import_btn.setText(f"Import {len(self._new):,} Records")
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
                    self._import_btn.setText(f"Import {len(self._new):,} Records")
                return
            entries = [ReconciliationEntry.from_doc(d) for d in gate.rows]
            from tahmeed.ui.widgets.upload_busy import UploadBusy

            total = len(entries)
            with UploadBusy(
                self, f"Saving {total:,} rows…", title="Import"
            ) as busy:
                busy.update(
                    f"Saving {total:,} rows…",
                    value=0,
                    maximum=max(1, total),
                )
                await busy.tick()
                saved = await recon_svc.save_reconciliation_rows(entries)
                busy.update(
                    f"Saved {saved:,} rows",
                    value=max(1, total),
                    maximum=max(1, total),
                )
                await busy.tick()
            self._last_station_summary = recon_svc.format_station_counts(
                e.station for e in entries
            )
            self.imported.emit(saved)
            self.accept()
        except Exception as exc:
            QMessageBox.critical(self, "Import Error", str(exc))
            self._import_btn.setEnabled(True)
            self._import_btn.setText(f"Import {len(self._new):,} Records")


# ═══════════════════════════════════════════════════════════════════════════════
#  Upload browse / detail widgets
# ═══════════════════════════════════════════════════════════════════════════════

_RECON_BROWSE_HEADERS = [
    "UPLOAD DATE", "FILE NAME", "STATIONS", "RECORDS", "TOTAL CHARGE", "SCHEDULE PERIOD",
]


def _make_bonds_chrome_kpi() -> Tuple[QWidget, QLabel, QLabel, QLabel, QLabel]:
    """Compact Invoiced / Confirmed / Variance / Disputed for the ribbon far-right."""
    from tahmeed.ui.accountant.separate_expenses import _ribbon_kpi_row

    wrap = QWidget()
    wrap.setStyleSheet("background:transparent;")
    wrap.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
    vl = QVBoxLayout(wrap)
    vl.setContentsMargins(8, 2, 4, 2)
    vl.setSpacing(2)
    inv_row, inv = _ribbon_kpi_row(
        "mdi.file-document-outline", "Inv $ —", color=_T1, weight=700,
    )
    conf_row, conf = _ribbon_kpi_row(
        "mdi.check-circle-outline", "Conf $ —", color=_GREEN, weight=700,
    )
    var_row, var = _ribbon_kpi_row(
        "mdi.swap-horizontal", "Var $ —", color=_AMBER, weight=700,
    )
    disp_row, disp = _ribbon_kpi_row(
        "mdi.alert-outline", "Disp 0", color=_T2, weight=600,
    )
    for lbl in (inv, conf, var, disp):
        lbl._chrome_kpi = True  # type: ignore[attr-defined]
    vl.addWidget(inv_row)
    vl.addWidget(conf_row)
    vl.addWidget(var_row)
    vl.addWidget(disp_row)
    return wrap, inv, conf, var, disp


class _ReconAllEntries(_LiftedFiltersMixin, QWidget):
    """Flat, filterable list of every SM Burhani record for one table.

    Search / year / month live in the feed chrome bar; station chips stay here.
    """

    def __init__(self, table: str, cols, bonds: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._table = table
        self._cols = cols
        self._bonds = bonds
        self._station = ""
        self._search = ""
        self._year = 0
        self._month = 0
        self._loaded = 0
        self._total = 0
        self._loading = False
        self._build()

    def _build_filter_controls(self) -> None:
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Search PRN, SM ref, importer, truck…")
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

        self._register_chrome_filters(
            self._search_edit, self._year_cb, self._month_cb,
        )

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        self._build_filter_controls()
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(6)

        self._tabs = _StationTabBar(allow_add=self._bonds)
        self._tabs.station_changed.connect(self._on_station)
        self._tabs.add_requested.connect(self._add_station)
        vl.addWidget(self._tabs)

        if self._bonds:
            (
                self._summary,
                self._inv_lbl,
                self._conf_lbl,
                self._var_lbl,
                self._disp_lbl,
            ) = _make_bonds_chrome_kpi()
            self._register_chrome_summary(self._summary)

        self._tbl = _make_table([c[0] for c in self._cols])
        self._table_widget = self._tbl  # alias for ribbon print/columns helpers
        hdr = self._tbl.horizontalHeader()
        for i, (_, _f, width, _a, _m) in enumerate(self._cols):
            self._tbl.setColumnWidth(i, width)
            hdr.setSectionResizeMode(i, QHeaderView.Interactive)
        hdr.setStretchLastSection(True)
        self._tbl.verticalScrollBar().valueChanged.connect(self._on_scroll)
        vl.addWidget(self._tbl, 1)

        self._status_lbl = _lbl("", size=11, color=_TM)
        self._status_lbl.setAlignment(Qt.AlignCenter)
        vl.addWidget(self._status_lbl)

    def autofit_columns(self) -> None:
        self._tbl.resizeColumnsToContents()

    def _clear_filters(self) -> None:
        self._search = ""
        self._year = 0
        self._month = 0
        self._search_edit.blockSignals(True)
        self._search_edit.setText("")
        self._search_edit.blockSignals(False)
        self._year_cb.blockSignals(True)
        self._year_cb.setCurrentIndex(0)
        self._year_cb.blockSignals(False)
        self._month_cb.blockSignals(True)
        self._month_cb.setCurrentIndex(0)
        self._month_cb.setEnabled(False)
        self._month_cb.blockSignals(False)
        self._reset_and_load()

    def refresh(self) -> None:
        asyncio.ensure_future(self._load_stations())

    def show_all_stations(self) -> None:
        self._station = recon_svc.ALL_STATION_SLUG

    def _station_filter(self) -> str:
        return recon_svc.station_query_value(self._station)

    async def _load_stations(self) -> None:
        try:
            stations = await recon_svc.get_recon_stations(self._table)
        except Exception as exc:
            self._status_lbl.setText(f"Failed to load stations: {exc}")
            hide_widget_loading(self)
            return
        if not stations and not self._bonds:
            self._tabs.setVisible(False)
            self._station = ""
            await self._reload_years_and_data()
            return
        self._tabs.setVisible(True)
        chips = [{"slug": recon_svc.ALL_STATION_SLUG, "name": "All"}] + [
            {"slug": st["slug"], "name": st.get("name") or recon_svc.station_display_name(st["slug"])}
            for st in recon_svc.unique_station_docs(stations)
        ]
        active = self._station or recon_svc.ALL_STATION_SLUG
        self._tabs.set_stations(chips, active=active)
        self._station = self._tabs.active
        await self._reload_years_and_data()

    async def _reload_years_and_data(self) -> None:
        try:
            years = await recon_svc.get_recon_available_years(self._table, self._station_filter())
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
        self._tbl.setRowCount(0)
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
        self._update_status()
        show_widget_loading(self, "Loading reconciliation…")
        month = self._effective_month()
        ok = False
        try:
            try:
                rows, total = await asyncio.gather(
                    recon_svc.get_recon_all_records(
                        self._table, self._station_filter(), self._search, self._year, month, _SCROLL_CHUNK, 0,
                    ),
                    recon_svc.count_recon_all_records(
                        self._table, self._station_filter(), self._search, self._year, month,
                    ),
                )
            except Exception as exc:
                self._status_lbl.setText(f"Failed to load records: {exc}")
                return
            try:
                totals = await recon_svc.get_recon_all_totals(
                    self._table, self._station_filter(), self._search, self._year, month,
                )
            except Exception:
                totals = {
                    "count": total,
                    "invoiced": 0.0,
                    "confirmed": 0.0,
                    "variance": 0.0,
                    "disputed": 0,
                }
            self._total = total
            self._append_rows(rows)
            self._loaded = len(rows)
            if self._bonds:
                self._inv_lbl.setText(f"Inv $ {totals.get('invoiced', 0):,.0f}")
                self._conf_lbl.setText(f"Conf $ {totals.get('confirmed', 0):,.0f}")
                self._var_lbl.setText(f"Var $ {totals.get('variance', 0):,.0f}")
                self._disp_lbl.setText(f"Disp {totals.get('disputed', 0)}")
            ok = True
        except Exception as exc:
            self._status_lbl.setText(f"Failed to load records: {exc}")
            ok = False
        finally:
            self._loading = False
            hide_widget_loading(self)
            if ok:
                self._update_status()

    async def _load_more(self) -> None:
        if self._loading or self._loaded >= self._total:
            return
        self._loading = True
        self._update_status()
        month = self._effective_month()
        try:
            rows = await recon_svc.get_recon_all_records(
                self._table, self._station_filter(), self._search, self._year, month, _SCROLL_CHUNK, self._loaded,
            )
        except Exception:
            self._loading = False
            self._update_status()
            return
        if rows:
            self._append_rows(rows)
            self._loaded += len(rows)
        self._loading = False
        self._update_status()

    def _append_rows(self, rows: List[ReconciliationEntry]) -> None:
        t = self._tbl
        for e in rows:
            r = t.rowCount()
            t.insertRow(r)
            for c, (_, field, _w, align, mono) in enumerate(self._cols):
                flag = {"left": Qt.AlignLeft, "right": Qt.AlignRight, "center": Qt.AlignHCenter}[align] | Qt.AlignVCenter
                color = _RED if (field == "charge" and (e.charge or 0) < 0) else ""
                t.setItem(r, c, _cell(_fmt_recon_value(e, field), flag, mono=mono, color=color))
            _finish_table_row(t, r)

    def _on_scroll(self, value: int) -> None:
        bar = self._tbl.verticalScrollBar()
        if bar.maximum() <= 0:
            return
        if value >= bar.maximum() - 24:
            asyncio.ensure_future(self._load_more())

    def _on_search(self, text: str) -> None:
        self._search = text
        self._reset_and_load()

    def _on_year(self, _idx: int) -> None:
        self._year = int(self._year_cb.currentData() or 0)
        has_year = self._year > 0
        self._month_cb.setEnabled(has_year)
        if not has_year:
            self._month_cb.blockSignals(True)
            self._month_cb.setCurrentIndex(0)
            self._month_cb.blockSignals(False)
            self._month = 0
        self._reset_and_load()

    def _on_month(self, _idx: int) -> None:
        self._month = int(self._month_cb.currentData() or 0)
        self._reset_and_load()

    def _on_station(self, slug: str) -> None:
        self._station = slug
        self._year = 0
        self._month = 0
        asyncio.ensure_future(self._reload_years_and_data())

    def _add_station(self) -> None:
        dlg = _AddStationDialog(parent=self)
        dlg.submitted.connect(lambda name, border: asyncio.ensure_future(self._do_add_station(name, border)))
        dlg.exec()

    async def _do_add_station(self, name: str, border: str) -> None:
        await recon_svc.add_recon_station(name, border, self._table)
        await self._load_stations()


class _StationTabBar(QWidget):
    station_changed = Signal(str)   # slug
    add_requested = Signal()

    def __init__(self, parent: QWidget | None = None, *, allow_add: bool = True) -> None:
        super().__init__(parent)
        self.setStyleSheet("background:transparent;")
        self._allow_add = allow_add
        self._hl = QHBoxLayout(self)
        self._hl.setContentsMargins(0, 0, 0, 0)
        self._hl.setSpacing(6)
        self._buttons: Dict[str, QPushButton] = {}
        self._active = ""

    def _chip_ss(self, active: bool) -> str:
        if active:
            return (
                f"QPushButton{{background:{_BLUE};color:#FFF;border:none;"
                "border-radius:15px;font-size:12px;font-weight:600;"
                "font-family:'Segoe UI';padding:0 16px;}"
            )
        return (
            f"QPushButton{{background:{_WHITE};color:{_T2};border:1px solid {_BORDER};"
            "border-radius:15px;font-size:12px;"
            "font-family:'Segoe UI';padding:0 16px;}"
            f"QPushButton:hover{{background:{_BG};color:{_T1};}}"
        )

    def _make_chip(self, slug: str, name: str) -> QPushButton:
        chip = QPushButton(name)
        chip.setFlat(True)
        chip.setAutoDefault(False)
        chip.setDefault(False)
        chip.setCursor(Qt.PointingHandCursor)
        chip.setFixedHeight(30)
        chip.setStyleSheet(self._chip_ss(False))
        chip.clicked.connect(lambda _=False, s=slug: self._select(s))
        return chip

    def set_stations(self, stations: List[dict], active: str = "") -> None:
        while self._hl.count():
            item = self._hl.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._buttons.clear()

        for st in stations:
            slug, name = st["slug"], st["name"]
            if not slug or slug in self._buttons:
                continue
            chip = self._make_chip(slug, name)
            self._buttons[slug] = chip
            self._hl.addWidget(chip)

        if self._allow_add:
            add = QPushButton("+ Add Station")
            add.setFlat(True)
            add.setAutoDefault(False)
            add.setDefault(False)
            add.setCursor(Qt.PointingHandCursor)
            add.setFixedHeight(30)
            add.setStyleSheet(
                f"QPushButton{{background:transparent;color:{_BLUE};border:1px dashed {_BLUE};"
                "border-radius:15px;font-size:12px;font-weight:600;"
                "font-family:'Segoe UI';padding:0 14px;}"
                f"QPushButton:hover{{background:{_BLUE_L};}}"
            )
            add.clicked.connect(self.add_requested.emit)
            self._hl.addWidget(add)
        self._hl.addStretch()

        if self._buttons:
            self._select(active if active in self._buttons else next(iter(self._buttons)),
                         emit=False)

    def _select(self, slug: str, emit: bool = True) -> None:
        self._active = slug
        for s, chip in self._buttons.items():
            chip.setStyleSheet(self._chip_ss(s == slug))
        if emit:
            self.station_changed.emit(slug)

    @property
    def active(self) -> str:
        return self._active


class _AddStationDialog(QDialog):
    submitted = Signal(str, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add Station")
        self.setMinimumWidth(380)
        self.setStyleSheet(f"background:{_WHITE};")
        vl = QVBoxLayout(self)
        vl.setSpacing(12)
        vl.setContentsMargins(20, 20, 20, 20)

        form = QFormLayout()
        form.setSpacing(10)
        self._name = QLineEdit()
        self._name.setPlaceholderText("e.g. Mwami")
        self._name.setStyleSheet(_input_ss())
        self._border = QLineEdit()
        self._border.setPlaceholderText("e.g. Zambia – Malawi border")
        self._border.setStyleSheet(_input_ss())
        form.addRow("Station Name *", self._name)
        form.addRow("Border Post", self._border)
        vl.addLayout(form)
        vl.addWidget(_hsep())

        btn_row = QWidget()
        btn_row.setStyleSheet("background:transparent;")
        brl = QHBoxLayout(btn_row)
        brl.setContentsMargins(0, 0, 0, 0)
        brl.addStretch()
        cancel = _btn("Cancel", primary=False)
        cancel.clicked.connect(self.reject)
        brl.addWidget(cancel)
        add = _btn("Add Station", "mdi.plus-circle-outline")
        add.clicked.connect(self._submit)
        brl.addWidget(add)
        vl.addWidget(btn_row)

    def _submit(self) -> None:
        name = self._name.text().strip()
        if not name:
            QMessageBox.warning(self, "Validation", "Station name is required.")
            return
        self.submitted.emit(name, self._border.text().strip())
        self.accept()


class _ReconUploadBrowse(QWidget):
    """Table of every import batch for one SM Burhani table type."""

    upload_clicked = Signal(object)
    delete_clicked = Signal(object)

    def __init__(self, table: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._table = table
        self._uploads: List[dict] = []
        self._build()

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)

        self._totals = _TotalsBar([("charge", "$ "), ("count", "Total records: ")])
        vl.addWidget(self._totals)

        self._table_w = _make_table(_RECON_BROWSE_HEADERS)
        self._table_w.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self._table_w.horizontalHeader().setStretchLastSection(True)
        self._table_w.setColumnWidth(0, 150)
        self._table_w.setColumnWidth(1, 240)
        self._table_w.setColumnWidth(2, 200)
        self._table_w.setColumnWidth(3, 80)
        self._table_w.setColumnWidth(4, 120)
        self._table_w.setStyleSheet(_table_style())
        self._table_w.setCursor(Qt.PointingHandCursor)
        self._table_w.cellClicked.connect(self._on_row_clicked)
        self._table_w.setContextMenuPolicy(Qt.CustomContextMenu)
        self._table_w.customContextMenuRequested.connect(self._on_menu)
        vl.addWidget(self._table_w, 1)

        self._hint = _lbl(
            "Click any row to view its records · right-click to delete an upload.",
            size=11, color=_TM,
        )
        self._hint.setAlignment(Qt.AlignCenter)
        vl.addWidget(self._hint)

    def refresh(self) -> None:
        asyncio.ensure_future(self._load())

    async def _load(self) -> None:
        show_widget_loading(self, "Loading uploads…")
        try:
            uploads = await recon_svc.get_recon_uploads(self._table)
            self._uploads = uploads
            self._fill(uploads)
            self._hint.setText(
                "Click any row to view its records · right-click to delete an upload."
            )
        except Exception as exc:
            self._uploads = []
            self._fill([])
            self._hint.setText(f"Failed to load uploads: {exc}")
        finally:
            hide_widget_loading(self)

    def _fill(self, uploads: List[dict]) -> None:
        t = self._table_w
        t.setRowCount(0)
        total_charge = 0.0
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
            count = int(up.get("record_count", 0) or 0)
            try:
                charge = float(up.get("total_charge", 0) or 0)
            except (TypeError, ValueError):
                charge = 0.0
            period = str(up.get("schedule_period") or "—").strip() or "—"
            stations = [
                recon_svc.station_display_name(s) for s in (up.get("stations") or [])
            ]
            station_txt = ", ".join(stations) if stations else "—"

            t.setItem(r, 0, _cell(date_str))
            t.setItem(r, 1, _cell(up.get("source_filename") or "Unknown"))
            t.setItem(r, 2, _cell(station_txt))
            t.setItem(r, 3, _cell(f"{count:,}", align=Qt.AlignCenter | Qt.AlignVCenter))
            t.setItem(r, 4, _cell(
                _fmt_num(charge, "$ ", 0),
                mono=True, align=Qt.AlignRight | Qt.AlignVCenter,
            ))
            t.setItem(r, 5, _cell(period))
            _finish_table_row(t, r)
            total_charge += charge
            total_recs += count

        self._totals.set_total("charge", total_charge, "$ ")
        self._totals.set_total("count", total_recs, "")

    def _on_row_clicked(self, row: int, _col: int) -> None:
        if row < len(self._uploads):
            self.upload_clicked.emit(self._uploads[row])

    def _on_menu(self, pos) -> None:
        row = self._table_w.rowAt(pos.y())
        if not (0 <= row < len(self._uploads)):
            return
        menu = apply_light_menu(QMenu(self))
        act = menu.addAction("Delete this upload")
        if menu.exec(self._table_w.viewport().mapToGlobal(pos)) == act:
            self.delete_clicked.emit(self._uploads[row])


class _ReconUploadDetail(QWidget):
    """Full record table for a single SM Burhani upload batch."""

    back_requested = Signal()
    delete_requested = Signal(object)

    def __init__(
        self,
        table: str,
        title: str,
        cols,
        bonds: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._table = table
        self._title = title
        self._cols = cols
        self._bonds = bonds
        self._upload_id = ""
        self._station = recon_svc.ALL_STATION_SLUG
        self._search = ""
        self._upload_doc: dict = {}
        self._loaded = 0
        self._total = 0
        self._loading = False
        self._build()

    def _build(self) -> None:
        self.setStyleSheet("background:transparent;")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)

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
        delete_btn = _btn("Delete Upload", "mdi.trash-can-outline", danger=True, height=30)
        delete_btn.clicked.connect(self._request_delete)
        navl.addWidget(delete_btn)
        export_btn = _btn("Export", "mdi.download-outline", primary=False, height=30)
        export_btn.clicked.connect(self._export)
        navl.addWidget(export_btn)
        vl.addWidget(nav)

        self._info_lbl = _lbl("", size=12, weight=600, color=_T1)
        vl.addWidget(self._info_lbl)

        self._tabs = _StationTabBar(allow_add=False)
        self._tabs.station_changed.connect(self._on_station)
        vl.addWidget(self._tabs)

        if self._bonds:
            self._summary = QFrame()
            self._summary.setStyleSheet(
                f"QFrame{{background:{_BLUE_L};border:1px solid #BFDBFE;border-radius:6px;}}"
            )
            sl = QHBoxLayout(self._summary)
            sl.setContentsMargins(16, 10, 16, 10)
            sl.setSpacing(28)
            self._inv_lbl = _lbl("Invoiced: —", size=12, weight=600)
            self._conf_lbl = _lbl("Confirmed: —", size=12, weight=600, color=_GREEN)
            self._var_lbl = _lbl("Variance: —", size=12, weight=600, color=_AMBER)
            self._disp_lbl = _lbl("Disputed: 0", size=12, color=_T2)
            sl.addWidget(self._inv_lbl)
            sl.addWidget(self._conf_lbl)
            sl.addWidget(self._var_lbl)
            sl.addWidget(self._disp_lbl)
            sl.addStretch()
            vl.addWidget(self._summary)

        tb = QWidget()
        tb.setStyleSheet("background:transparent;")
        tbl = QHBoxLayout(tb)
        tbl.setContentsMargins(0, 0, 0, 0)
        tbl.setSpacing(8)
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Search PRN, SM ref, importer, truck…")
        self._search_edit.setFixedWidth(300)
        self._search_edit.setStyleSheet(_input_ss())
        self._search_edit.textChanged.connect(self._on_search)
        tbl.addWidget(self._search_edit)
        tbl.addStretch()
        self._schedule_lbl = _lbl("", size=11, color=_TM)
        tbl.addWidget(self._schedule_lbl)
        vl.addWidget(tb)

        self._tbl = _make_table([c[0] for c in self._cols])
        hdr = self._tbl.horizontalHeader()
        for i, (_, _f, width, _a, _m) in enumerate(self._cols):
            self._tbl.setColumnWidth(i, width)
            hdr.setSectionResizeMode(i, QHeaderView.Interactive)
        hdr.setStretchLastSection(True)
        vl.addWidget(self._tbl, 1)

        self._totals = _TotalsBar([("charge", "$ "), ("count", "Records: ")])
        vl.addWidget(self._totals)
        self._tbl.verticalScrollBar().valueChanged.connect(self._on_scroll)

        self._status_lbl = _lbl("", size=11, color=_TM)
        self._status_lbl.setAlignment(Qt.AlignCenter)
        vl.addWidget(self._status_lbl)

    def load_upload(self, upload_doc: dict) -> None:
        self._upload_doc = upload_doc or {}
        self._upload_id = str(upload_doc.get("_id") or "")
        self._station = recon_svc.ALL_STATION_SLUG
        filename = upload_doc.get("source_filename") or "Unknown file"
        count = int(upload_doc.get("record_count", 0))
        charge = float(upload_doc.get("total_charge", 0))
        period = str(upload_doc.get("schedule_period") or "").strip()
        import_dt = upload_doc.get("import_date")
        date_str = (
            import_dt.strftime("%d %b %Y")
            if isinstance(import_dt, datetime) else ""
        )
        self._crumb_lbl.setText(f"Uploads  ›  {filename}")
        self._info_lbl.setText(
            f"{filename}   •   {count:,} records   •   $ {charge:,.0f}   •   {date_str}"
        )
        self._schedule_lbl.setText(period)
        self._totals.set_total("charge", charge, "$ ")
        self._totals.set_total("count", count, "")

        self._search = ""
        self._search_edit.blockSignals(True)
        self._search_edit.setText("")
        self._search_edit.blockSignals(False)

        asyncio.ensure_future(self._load_stations())

    def _request_delete(self) -> None:
        doc = self._upload_doc or ({"_id": self._upload_id} if self._upload_id else {})
        if doc.get("_id"):
            self.delete_requested.emit(doc)

    def _reset_and_load(self) -> None:
        self._loaded = 0
        self._total = 0
        self._tbl.setRowCount(0)
        asyncio.ensure_future(self._load_initial())

    def _update_status(self) -> None:
        if self._loading:
            suffix = "  •  Loading…"
        elif self._loaded >= self._total:
            suffix = ""
        else:
            suffix = "  •  Scroll down for more"
        self._status_lbl.setText(f"Showing {self._loaded:,} of {self._total:,}{suffix}")

    def _station_filter(self) -> str:
        return recon_svc.station_query_value(self._station)

    async def _load_stations(self) -> None:
        try:
            stations = recon_svc.unique_station_docs(
                await recon_svc.get_recon_upload_stations(
                    self._upload_id, self._table,
                )
            )
        except Exception as exc:
            self._status_lbl.setText(f"Failed to load stations: {exc}")
            hide_widget_loading(self)
            return
        if not stations:
            self._tabs.setVisible(False)
            self._station = ""
            self._reset_and_load()
            return
        self._tabs.setVisible(True)
        chips = stations
        if len(stations) > 1:
            chips = [{"slug": recon_svc.ALL_STATION_SLUG, "name": "All"}] + stations
            active = self._station or recon_svc.ALL_STATION_SLUG
        else:
            active = self._station if self._station in {s["slug"] for s in stations} else stations[0]["slug"]
        self._tabs.set_stations(chips, active=active)
        self._station = self._tabs.active
        self._reset_and_load()

    def _on_station(self, slug: str) -> None:
        self._station = slug
        self._reset_and_load()

    async def _load_initial(self) -> None:
        if not self._upload_id or self._loading:
            return
        self._loading = True
        self._update_status()
        show_widget_loading(self, "Loading upload records…")
        ok = False
        try:
            try:
                rows, total = await asyncio.gather(
                    recon_svc.get_recon_upload_records(
                        self._upload_id, self._table, self._station_filter(), self._search, _SCROLL_CHUNK, 0,
                    ),
                    recon_svc.count_recon_upload_records(
                        self._upload_id, self._table, self._station_filter(), self._search,
                    ),
                )
            except Exception as exc:
                self._status_lbl.setText(f"Failed to load records: {exc}")
                return
            try:
                totals = await recon_svc.get_recon_upload_totals(
                    self._upload_id, self._table, self._station_filter(),
                )
            except Exception:
                totals = {
                    "count": total,
                    "invoiced": 0.0,
                    "confirmed": 0.0,
                    "variance": 0.0,
                    "disputed": 0,
                }
            self._total = total
            self._append_rows(rows)
            self._loaded = len(rows)
            self._totals.set_total("charge", totals.get("invoiced", 0.0), "$ ")
            self._totals.set_total("count", totals.get("count", total), "")
            if self._bonds:
                self._inv_lbl.setText(f"Invoiced: $ {totals.get('invoiced', 0):,.0f}")
                self._conf_lbl.setText(f"Confirmed: $ {totals.get('confirmed', 0):,.0f}")
                self._var_lbl.setText(f"Variance: $ {totals.get('variance', 0):,.0f}")
                self._disp_lbl.setText(f"Disputed: {totals.get('disputed', 0)}")
            ok = True
        except Exception as exc:
            self._status_lbl.setText(f"Failed to load records: {exc}")
            ok = False
        finally:
            self._loading = False
            hide_widget_loading(self)
            if ok:
                self._update_status()

    async def _load_more(self) -> None:
        if not self._upload_id or self._loading or self._loaded >= self._total:
            return
        self._loading = True
        self._update_status()
        try:
            rows = await recon_svc.get_recon_upload_records(
                self._upload_id, self._table, self._station_filter(), self._search, _SCROLL_CHUNK, self._loaded,
            )
        except Exception:
            self._loading = False
            self._update_status()
            return
        if rows:
            self._append_rows(rows)
            self._loaded += len(rows)
        self._loading = False
        self._update_status()

    def _append_rows(self, rows: List[ReconciliationEntry]) -> None:
        t = self._tbl
        for e in rows:
            r = t.rowCount()
            t.insertRow(r)
            for c, (_, field, _w, align, mono) in enumerate(self._cols):
                flag = {"left": Qt.AlignLeft, "right": Qt.AlignRight,
                        "center": Qt.AlignHCenter}[align] | Qt.AlignVCenter
                color = _RED if (field == "charge" and (e.charge or 0) < 0) else ""
                t.setItem(r, c, _cell(_fmt_recon_value(e, field), flag, mono=mono, color=color))
            _finish_table_row(t, r)

    def _on_search(self, text: str) -> None:
        self._search = text
        self._reset_and_load()

    def _on_scroll(self, value: int) -> None:
        bar = self._tbl.verticalScrollBar()
        if bar.maximum() <= 0:
            return
        if value >= bar.maximum() - 24:
            asyncio.ensure_future(self._load_more())

    def _export(self) -> None:
        asyncio.ensure_future(self._do_export())

    async def _do_export(self) -> None:
        if not _HAS_OPENPYXL:
            QMessageBox.critical(self, "Missing Dependency",
                                 "openpyxl is required for Excel export.")
            return
        from openpyxl.styles import Font, PatternFill, Alignment
        from openpyxl.utils import get_column_letter

        from tahmeed.ui.widgets.export_runner import (
            attach_export_overlay,
            fetch_records_with_progress,
            hide_export_busy,
            show_export_busy,
        )

        upload_id = self._upload_id
        table = self._table
        station = self._station_filter()
        search = self._search
        overlay = attach_export_overlay(self)
        show_export_busy(overlay, "Loading reconciliation rows…", maximum=0)
        try:
            rows = await fetch_records_with_progress(
                overlay,
                lambda *, limit, skip: recon_svc.get_recon_upload_records(
                    upload_id, table, station, search, limit=limit, skip=skip,
                ),
                phase="Loading reconciliation rows",
                count_fn=lambda: recon_svc.count_recon_upload_records(
                    upload_id, table, station, search,
                ),
            )
        finally:
            hide_export_busy(self)

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = self._title[:28]
        last_col = len(self._cols)
        col_end = get_column_letter(last_col)

        ws.merge_cells(f"A1:{col_end}1")
        ws["A1"] = "TAHMEED COACH TZ LTD"
        ws["A1"].font = Font(name="Segoe UI", bold=True, size=14, color="1B2B4B")
        ws["A1"].alignment = Alignment(horizontal="center")
        sub = self._title + (f" — {recon_svc.station_display_name(self._station)}" if self._station_filter() else " — All stations")
        ws.merge_cells(f"A2:{col_end}2")
        ws["A2"] = sub
        ws["A2"].font = Font(name="Segoe UI", bold=True, size=11, color="374151")
        ws["A2"].alignment = Alignment(horizontal="center")
        ws.append([])

        ws.append([c[0] for c in self._cols])
        hdr_row = ws.max_row
        grey = PatternFill("solid", fgColor="F1F5F9")
        for cell in ws[hdr_row]:
            cell.font = Font(name="Segoe UI", bold=True, size=10, color="6B7280")
            cell.fill = grey
            cell.alignment = Alignment(horizontal="center", vertical="center")

        alt = PatternFill("solid", fgColor="F9FAFB")
        charge_total = 0.0
        for i, e in enumerate(rows):
            charge_total += e.charge or 0.0
            ws.append([_fmt_recon_value(e, c[1]).replace("$ ", "") for c in self._cols])
            if i % 2:
                for cell in ws[ws.max_row]:
                    cell.fill = alt

        ws.append([])
        total_row = ["" for _ in self._cols]
        total_row[0] = "TOTAL"
        total_row[-1] = f"$ {charge_total:,.0f}"
        ws.append(total_row)
        ws.cell(ws.max_row, 1).font = Font(name="Segoe UI", bold=True, size=11)
        ws.cell(ws.max_row, last_col).font = Font(name="Cascadia Code", bold=True, size=11)

        for idx, (_, _f, width, _a, _m) in enumerate(self._cols, 1):
            ws.column_dimensions[get_column_letter(idx)].width = max(10, width // 7)
        ws.freeze_panes = ws.cell(hdr_row + 1, 1)

        tag = recon_svc.station_display_name(self._station).replace(" ", "_")
        default = f"SM_Burhani_{self._title.replace(' ', '_')}_{tag}.xlsx"
        path, _ = QFileDialog.getSaveFileName(self, "Export", default, "Excel Files (*.xlsx)")
        if path:
            try:
                wb.save(path)
                QMessageBox.information(self, "Export Complete",
                                        f"Exported {len(rows):,} records to:\n{path}")
            except Exception as exc:
                QMessageBox.critical(self, "Save Error", f"Could not save file:\n{exc}")


class _ReconShellWidget(_FeedRibbonPageMixin, QWidget):
    """All Entries + Uploads + Skipped shell for one SM Burhani table.

    Chrome: title + QB-style ribbon + filters left / tabs right (same as
    Separate Expenses feeds).
    """

    _ribbon_uploads_tab = 1
    _ribbon_filter_tab_indexes = {0}

    def __init__(
        self,
        table: str,
        title: str,
        icon: str,
        cols,
        import_label: str,
        bonds: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._table = table
        self._title = title
        self._icon = icon
        self._cols = cols
        self._import_label = import_label
        self._bonds = bonds
        self._build()

    def _build(self) -> None:
        from tahmeed.ui.widgets.feed_ribbon_toolbar import FeedRibbonToolbar

        self.setStyleSheet(f"background:{_BG};")
        vl = QVBoxLayout(self)
        vl.setContentsMargins(16, 12, 16, 12)
        vl.setSpacing(8)

        vl.addWidget(_PageHeader(self._title, self._icon))

        # Two-line import label when the string is long (ribbon text-under-icon).
        import_lbl = self._import_label
        if " " in import_lbl and "\n" not in import_lbl:
            parts = import_lbl.split(" ", 1)
            import_lbl = f"{parts[0]}\n{parts[1]}"
        self._ribbon = FeedRibbonToolbar(
            import_label=import_lbl,
            import_tip=self._import_label,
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

        self._all_entries = _ReconAllEntries(self._table, self._cols, bonds=self._bonds)
        self._main_stack.addWidget(self._all_entries)

        upload_host = QWidget()
        upload_host.setStyleSheet("background:transparent;")
        upload_vl = QVBoxLayout(upload_host)
        upload_vl.setContentsMargins(0, 0, 0, 0)
        upload_vl.setSpacing(0)

        self._upload_stack = QStackedWidget()
        self._upload_stack.setStyleSheet("background:transparent;")

        self._browse = _ReconUploadBrowse(self._table)
        self._browse.upload_clicked.connect(self._show_detail)
        self._browse.delete_clicked.connect(self._on_delete_upload)
        self._upload_stack.addWidget(self._browse)

        self._detail = _ReconUploadDetail(
            self._table, self._title, self._cols, bonds=self._bonds,
        )
        self._detail.back_requested.connect(self._show_browse)
        self._detail.delete_requested.connect(self._on_delete_upload)
        self._upload_stack.addWidget(self._detail)

        upload_vl.addWidget(self._upload_stack, 1)
        self._main_stack.addWidget(upload_host)

        from tahmeed.ui.accountant.skipped_trucks_tab import SkippedTrucksTab
        from tahmeed.ui.accountant.separate_expenses import _bind_skipped_segment_badge
        self._skipped = SkippedTrucksTab(self._table)
        _bind_skipped_segment_badge(
            self._tabs, 2, self._skipped, feed_key=self._table
        )
        self._main_stack.addWidget(self._skipped)

        self._tabs.tab_changed.connect(self._on_main_tab)
        vl.addWidget(self._main_stack, 1)
        self._sync_chrome_for_tab(0)

    def _on_main_tab(self, idx: int) -> None:
        self._main_stack.setCurrentIndex(idx)
        self._sync_chrome_for_tab(idx)
        # Lazy-load like Skipped — Uploads were never refreshed on tab open,
        # so the browse table stayed empty even when All Entries had rows.
        if idx == 1:
            self._show_browse()
        elif idx == 2:
            self._skipped.refresh()

    def refresh(self) -> None:
        # Only refresh the visible surface — Skipped loads when its tab is opened.
        # Prefetching Skipped on every open raced the All Entries load and surfaced
        # modal API errors while the main table still said "Loading…".
        idx = self._main_stack.currentIndex()
        if idx == 0:
            self._all_entries.refresh()
        elif idx == 1:
            self._show_browse()
        elif idx == 2 and hasattr(self, "_skipped"):
            self._skipped.refresh()

    def _show_browse(self) -> None:
        self._upload_stack.setCurrentIndex(0)
        self._browse.refresh()

    def _show_detail(self, upload_doc: dict) -> None:
        self._tabs.set_index(1, emit=False)
        self._main_stack.setCurrentIndex(1)
        self._upload_stack.setCurrentIndex(1)
        self._detail.load_upload(upload_doc)

    def _template_filename(self) -> str:
        if self._table == "rpa_schedule":
            return "SM_Burhani_RPA_Import_Template.xlsx"
        return "SM_Burhani_Bonds_Import_Template.xlsx"

    def _download_template(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Import Template",
            self._template_filename(),
            "Excel Files (*.xlsx)",
        )
        if not path:
            return
        headers = [c[0] for c in self._cols]
        try:
            _write_xlsx_template(path, self._title, headers)
            QMessageBox.information(
                self, "Template Saved",
                f"Empty template saved to:\n{path}\n\n"
                "Fill in your data using the column headers shown, then import the file.",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Template Error", str(exc))

    def _open_import(self) -> None:
        dlg = ReconImportDialog(self._table, self._title, self._cols, parent=self)
        dlg.imported.connect(self._on_imported)
        dlg.exec()

    def _on_imported(self, n: int) -> None:
        skipped = int(getattr(self.sender(), "_last_skipped", 0) or 0)
        stations = str(getattr(self.sender(), "_last_station_summary", "") or "").strip()
        msg = f"Imported {n:,} new records."
        if stations:
            msg += f"\n{stations}."
        if skipped:
            msg += f"\n{skipped:,} parked in Skipped for follow-up."
        QMessageBox.information(self, "Import Complete", msg)
        self._all_entries.show_all_stations()
        self._all_entries.refresh()
        self._show_browse()
        if skipped:
            self._tabs.set_index(2)
            self._skipped.refresh()
        else:
            self._tabs.set_index(1)

    def _on_delete_upload(self, upload_doc: dict) -> None:
        upload_id = str(upload_doc.get("_id") or "")
        if not upload_id:
            return
        filename = upload_doc.get("source_filename") or "Unknown file"
        count = int(upload_doc.get("record_count", 0))
        if show_question(
            self,
            "Delete Upload",
            f"Delete upload from \"{filename}\" and all {count:,} records?\n\nThis cannot be undone.",
        ) != QMessageBox.Yes:
            return
        asyncio.ensure_future(self._delete_upload(upload_id))

    async def _delete_upload(self, upload_id: str) -> None:
        try:
            deleted = await recon_svc.delete_recon_upload(upload_id, self._table)
        except Exception as exc:
            QMessageBox.critical(self, "Delete Error", str(exc))
            return
        if deleted <= 0:
            QMessageBox.warning(self, "Delete Upload", "No records were deleted.")
            return
        QMessageBox.information(
            self, "Upload Deleted", f"Removed {deleted:,} record{'s' if deleted != 1 else ''}."
        )
        self._all_entries.refresh()
        self._show_browse()
        if hasattr(self, "_skipped"):
            self._skipped.refresh()


# ═══════════════════════════════════════════════════════════════════════════════
#  RPA Schedule
# ═══════════════════════════════════════════════════════════════════════════════

class RPAScheduleWidget(_ReconShellWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(
            table="rpa_schedule",
            title="SM Burhani — RPA Schedule",
            icon="mdi.file-table-outline",
            cols=_RPA_COLS,
            import_label="Import RPA Schedule",
            parent=parent,
        )
        # Dashboard `_show_recon` always schedule_call(refresh) — avoid a double
        # load race that clears the table mid-flight and leaves "Loading…".


class BondsWidget(_ReconShellWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(
            table="bonds",
            title="SM Burhani — Bonds",
            icon="mdi.bank-outline",
            cols=_BONDS_COLS,
            import_label="Import Bonds Schedule",
            bonds=True,
            parent=parent,
        )
