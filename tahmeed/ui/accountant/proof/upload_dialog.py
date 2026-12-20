"""Upload WhatsApp exports — the canvas "Upload" dialog (with D15 wording).

Web export (.md, keeps reply quotes) + phone export (Android zip with media)
for 1–4 register days, optionally compared against a report Excel. Files go
up through the chunked upload; the server parses, stores and matches, and the
dialog closes then: scanning goes on in the background and the Proof page
re-matches as it finishes. A big phone zip goes up trimmed to the chosen
days' files. A warning shows when the exports end before the chosen days.
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from tahmeed.services import proof_service
from tahmeed.services.proof_preview import (
    ExportPreview,
    days_in,
    export_ends,
    preview_export,
    range_label,
    trim_phone_export,
)
from tahmeed.ui.accountant.proof import style as S

# The "Paid sheets (optional)" box in the import dialog. Off until it is needed again.
SHOW_PAID_SHEETS = False

_ZONE_READY = ("#9BD3AE", "#F3FBF6", "solid")
_ZONE_EMPTY = ("#C7CDD6", "#F9FAFB", "dashed")
_CHECK_CSS = f"QCheckBox, QRadioButton {{ font:13px {S.FONT}; color:{S.TEXT}; spacing:6px; background:transparent; }}"


def _mb(n: int) -> str:
    return f"{n / 1_048_576:.0f} MB" if n >= 1_048_576 else f"{max(1, n // 1024)} KB"


class _Zone(QFrame):
    def __init__(self, title: str, hint: str) -> None:
        super().__init__()
        self.setObjectName("zone")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(S.label(title, size=13, weight=700))
        top.addStretch()
        self.chip = S.chip("", "green")
        top.addWidget(self.chip)
        lay.addLayout(top)
        self.hint = S.label(hint, color=S.TEXT_3, wrap=True)
        lay.addWidget(self.hint)
        self.body = QVBoxLayout()
        self.body.setSpacing(6)
        lay.addLayout(self.body)
        lay.addStretch()
        self.set_state(False)

    def set_state(self, ready: bool, chip: str | None = None) -> None:
        border, bg, kind = _ZONE_READY if ready else _ZONE_EMPTY
        self.setStyleSheet(f"QFrame#zone {{ border:1.5px {kind} {border}; background:{bg}; border-radius:10px; }}")
        if chip is None:
            self.chip.setVisible(ready)
            S.set_chip(self.chip, "Ready", "green")
        else:
            self.chip.setVisible(True)
            S.set_chip(self.chip, chip, "red" if not ready else "green")

    def clear_body(self) -> None:
        while self.body.count():
            w = self.body.takeAt(0).widget()
            if w is not None:
                S.drop(w)


def _file_box(name: str, detail: str) -> QLabel:
    lab = QLabel(f"{name}<br><span style='color:{S.MUTED}'>{detail}</span>")
    lab.setTextFormat(Qt.RichText)
    lab.setWordWrap(True)
    lab.setStyleSheet(
        f"background:#fff; border:1px solid {S.BORDER}; border-radius:6px; padding:7px 8px;"
        f" font:12px {S.FONT}; color:{S.TEXT};"
    )
    return lab


def _dashed_button(text: str, border: str, color: str) -> QPushButton:
    b = QPushButton(text)
    b.setCursor(Qt.PointingHandCursor)
    b.setStyleSheet(
        f"QPushButton {{ font:12px {S.FONT}; border:1px dashed {border}; background:transparent;"
        f" border-radius:6px; padding:6px; color:{color}; }}"
        "QPushButton:hover { background:rgba(0,0,0,0.03); }"
    )
    return b


class _Tile(QFrame):
    def __init__(self, caption: str, sub: str = "") -> None:
        super().__init__()
        self.setObjectName("tile")
        self.setStyleSheet(f"QFrame#tile {{ background:{S.HEAD_BG}; border:none; border-radius:8px; }}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(1)
        lay.addWidget(S.label(caption, size=11, color=S.MUTED))
        self.value = S.label("—", size=17, weight=700)
        lay.addWidget(self.value)
        self.sub = S.label(sub or " ", size=11, color=S.MUTED)  # keeps tiles one height
        lay.addWidget(self.sub)

    def set(self, value: Any, sub: str | None = None) -> None:
        self.value.setText(str(value))
        if sub is not None:
            self.sub.setText(sub or " ")


class UploadDialog(QDialog):
    imported = Signal(object, object, str)  # start, end, report_id ("" = register)

    STEPS = ("upload", "read", "store", "scan", "match")

    def __init__(self, start: date, end: date, *, register_rows: tuple[int, float] = (0, 0.0),
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setModal(True)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._page_range = (start, end)
        self._register_rows = register_rows
        self._web: list[tuple[str, ExportPreview]] = []
        self._phone: tuple[str, ExportPreview] | None = None
        self._excel: str = ""
        # Paid sheets (the Excel a payment paid): {"name", "path", "blocks", "text"}
        self._sheets: list[dict[str, Any]] = []
        self._busy = False
        self._cancel = False
        self._tmp = ""
        self._ends: date | None = None
        self._build(start, end)
        self._refresh_all()

    # ── build

    def _build(self, start: date, end: date) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 24)
        panel = QFrame()
        panel.setObjectName("panel")
        panel.setFixedWidth(860)
        panel.setStyleSheet("QFrame#panel { background:#fff; border-radius:12px; }")
        shadow = QGraphicsDropShadowEffect(panel)
        shadow.setBlurRadius(50)
        shadow.setOffset(0, 20)
        shadow.setColor(QColor(0, 0, 0, 64))
        panel.setGraphicsEffect(shadow)
        outer.addWidget(panel)
        root = QVBoxLayout(panel)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # title
        head = QFrame()
        head.setObjectName("head")
        head.setStyleSheet(f"QFrame#head {{ border:none; border-bottom:1px solid {S.BORDER}; background:transparent; }}")
        hl = QHBoxLayout(head)
        hl.setContentsMargins(20, 16, 20, 16)
        tv = QVBoxLayout()
        tv.setSpacing(2)
        tv.addWidget(S.label("Upload WhatsApp exports", size=17, weight=700))
        tv.addWidget(S.label("Petty Cash group · for the register dates below", color=S.MUTED))
        hl.addLayout(tv)
        hl.addStretch()
        close = QPushButton("×")
        close.setFixedSize(36, 36)
        close.setCursor(Qt.PointingHandCursor)
        close.setStyleSheet(f"QPushButton {{ font:18px {S.FONT}; border:none; background:none; color:{S.MUTED}; }}")
        close.clicked.connect(self._on_cancel)
        hl.addWidget(close)
        root.addWidget(head)

        body = QVBoxLayout()
        body.setContentsMargins(20, 16, 20, 16)
        body.setSpacing(14)
        root.addLayout(body)

        # dates
        dates = QHBoxLayout()
        dates.setSpacing(12)
        self.d_from = self._date_field(start)
        self.d_to = self._date_field(end)
        for cap, field in (("From", self.d_from), ("To", self.d_to)):
            col = QVBoxLayout()
            col.setSpacing(4)
            col.addWidget(S.label(cap, color=S.TEXT_3))
            col.addWidget(field)
            dates.addLayout(col)
        self.lookback = QCheckBox("Include bills posted up to 24 h before")
        self.lookback.setChecked(True)
        self.lookback.setStyleSheet(_CHECK_CSS)
        dates.addWidget(self.lookback, 0, Qt.AlignBottom)
        self.days_chip = S.chip("", "indigo")
        dates.addWidget(self.days_chip, 0, Qt.AlignBottom)
        dates.addStretch()
        body.addLayout(dates)
        self.d_from.dateChanged.connect(self._dates_changed)
        self.d_to.dateChanged.connect(self._dates_changed)

        # zones
        zones = QGridLayout()
        zones.setHorizontalSpacing(12)
        self.z_web = _Zone("Web export", "chat.md — keeps who replied to what")
        self.z_phone = _Zone("Phone export", "Android .zip “with media” — images, PDFs, Excel")
        self.z_cmp = QFrame()
        self.z_cmp.setObjectName("cmp")
        self.z_cmp.setStyleSheet("QFrame#cmp { border:1.5px dashed #C7CDD6; background:#F9FAFB; border-radius:10px; }")
        cl = QVBoxLayout(self.z_cmp)
        cl.setContentsMargins(12, 12, 12, 12)
        cl.setSpacing(6)
        cl.addWidget(S.label("Compare against", size=13, weight=700))
        self.r_register = QRadioButton()
        self.r_report = QRadioButton()
        for r in (self.r_register, self.r_report):
            r.setStyleSheet(_CHECK_CSS.replace("13px", "12px"))
        self.r_register.setChecked(True)
        grp = QButtonGroup(self)
        grp.addButton(self.r_register)
        grp.addButton(self.r_report)
        cl.addWidget(self.r_register)
        cl.addWidget(self.r_report)
        self.excel_btn = _dashed_button("Choose Excel…", "#9CA3AF", S.TEXT_2)
        self.excel_btn.clicked.connect(self._choose_excel)
        cl.addWidget(self.excel_btn)
        cl.addStretch()
        zones.addWidget(self.z_web, 0, 0)
        zones.addWidget(self.z_phone, 0, 1)
        zones.addWidget(self.z_cmp, 0, 2)
        for i in range(3):
            zones.setColumnStretch(i, 1)
        body.addLayout(zones)

        # paid sheets: the Excel a payment paid (often "<Media omitted>" in the export)
        ps = QFrame()
        ps.setObjectName("sheetsbox")
        ps.setStyleSheet(f"QFrame#sheetsbox {{ border:1px solid {S.BORDER}; border-radius:10px; background:transparent; }}")
        pl = QHBoxLayout(ps)
        pl.setContentsMargins(14, 8, 10, 8)
        pl.setSpacing(8)
        pv = QVBoxLayout()
        pv.setSpacing(2)
        pv.addWidget(S.label("Paid sheets (optional)", size=13, weight=600))
        self.sheets_label = S.label("", color=S.MUTED, wrap=True)
        pv.addWidget(self.sheets_label)
        pl.addLayout(pv, 1)
        self.sheet_file_btn = S.ghost_button("+ Excel…", size=12, pad="5px 10px")
        self.sheet_file_btn.clicked.connect(self._add_sheet_file)
        self.sheet_paste_btn = S.ghost_button("+ Paste / type…", size=12, pad="5px 10px")
        self.sheet_paste_btn.clicked.connect(self._add_sheet_paste)
        self.sheet_clear_btn = S.ghost_button("Clear", size=12, pad="5px 10px")
        self.sheet_clear_btn.clicked.connect(self._clear_sheets)
        for w in (self.sheet_file_btn, self.sheet_paste_btn, self.sheet_clear_btn):
            pl.addWidget(w, 0, Qt.AlignVCenter)
        # Hidden for now; flip SHOW_PAID_SHEETS to bring the box back.
        ps.setVisible(SHOW_PAID_SHEETS)
        body.addWidget(ps)

        # smart scan (D15)
        scan = QFrame()
        scan.setObjectName("scanbox")
        scan.setStyleSheet(f"QFrame#scanbox {{ border:1px solid {S.BORDER}; border-radius:10px; background:transparent; }}")
        sl = QVBoxLayout(scan)
        sl.setContentsMargins(14, 10, 14, 10)
        sl.setSpacing(6)
        sl.addWidget(S.label("Smart scan", size=13, weight=600))
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(6)
        self.scan_on = QCheckBox("Scan images && PDFs (on the server, Tesseract)")
        self.scan_on.setChecked(True)
        always = [
            "Look only for trucks, amounts, control nos., TIN",
            "Check them against this day’s payments (allows 1 wrong digit)",
            "Read attached Excel (rows × unit, totals)",
            "Save files to server storage (backed up)",
        ]
        boxes = [self.scan_on]
        for text in always:
            c = QCheckBox(text)
            c.setChecked(True)
            c.setEnabled(False)  # D15: always on
            c.setToolTip("Always on")
            boxes.append(c)
        for i, c in enumerate(boxes):
            c.setStyleSheet(_CHECK_CSS)
            grid.addWidget(c, i // 2, i % 2)
        sl.addLayout(grid)
        body.addWidget(scan)

        # progress
        prog = QVBoxLayout()
        prog.setSpacing(8)
        steps = QHBoxLayout()
        steps.setSpacing(6)
        self._step_chips: dict[str, QLabel] = {}
        names = {"upload": "Upload", "read": "Read messages", "store": "Store files",
                 "scan": "Scan files", "match": "Match & check"}
        for i, k in enumerate(self.STEPS):
            if i:
                steps.addWidget(S.label("›", color="#9CA3AF"))
            c = S.chip(names[k], "grey")
            self._step_chips[k] = c
            steps.addWidget(c)
        steps.addStretch()
        prog.addLayout(steps)
        track = QFrame()
        track.setFixedHeight(6)
        track.setStyleSheet("background:#E5E7EB; border-radius:3px; border:none;")
        self._bar = QFrame(track)
        self._bar.setFixedHeight(6)
        self._bar.setFixedWidth(0)
        self._bar.setStyleSheet(f"background:{S.PRIMARY}; border-radius:3px; border:none;")
        self._track = track
        prog.addWidget(track)
        body.addLayout(prog)

        # the exports end before the chosen days
        self.warn = QFrame()
        self.warn.setObjectName("warn")
        self.warn.setStyleSheet("QFrame#warn { background:#FEF6E7; border:1px solid #F5D9A8; border-radius:8px; }")
        wl = QHBoxLayout(self.warn)
        wl.setContentsMargins(12, 8, 8, 8)
        wl.setSpacing(10)
        self.warn_text = S.label("", color="#8A4B08", wrap=True)
        wl.addWidget(self.warn_text, 1)
        self.warn_btn = S.ghost_button("", size=12, pad="5px 10px")
        self.warn_btn.clicked.connect(self._use_export_end)
        wl.addWidget(self.warn_btn)
        self.warn.hide()
        body.addWidget(self.warn)

        # preview tiles
        tiles = QGridLayout()
        tiles.setHorizontalSpacing(8)
        self.t_msgs = _Tile("Messages in range")
        self.t_bills = _Tile("Bills found")
        self.t_pays = _Tile("Payments found")
        self.t_files = _Tile("Files", " ")
        self.t_dupes = _Tile("Already stored", "duplicates skipped")
        for i, t in enumerate((self.t_msgs, self.t_bills, self.t_pays, self.t_files, self.t_dupes)):
            tiles.addWidget(t, 0, i)
            tiles.setColumnStretch(i, 1)
        body.addLayout(tiles)

        # footer
        foot = QFrame()
        foot.setObjectName("foot")
        foot.setStyleSheet(
            f"QFrame#foot {{ border:none; border-top:1px solid {S.BORDER}; background:#F9FAFB;"
            " border-bottom-left-radius:12px; border-bottom-right-radius:12px; }"
        )
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(20, 12, 20, 12)
        fl.setSpacing(8)
        self.note = S.label("Re-uploading the same export never creates duplicates.", color=S.MUTED, wrap=True)
        fl.addWidget(self.note, 1)
        self.cancel_btn = S.ghost_button("Cancel", pad="8px 14px")
        self.cancel_btn.clicked.connect(self._on_cancel)
        self.import_btn = S.primary_button("Import && match", pad="8px 16px")
        self.import_btn.clicked.connect(self._start_import)
        fl.addWidget(self.cancel_btn)
        fl.addWidget(self.import_btn)
        root.addWidget(foot)

    @staticmethod
    def _date_field(d: date) -> QDateEdit:
        e = QDateEdit(QDate(d.year, d.month, d.day))
        e.setCalendarPopup(True)
        e.setDisplayFormat("d MMM yyyy")
        e.setFixedWidth(130)
        e.setStyleSheet(
            f"QDateEdit {{ font:13px {S.FONT}; padding:7px 10px; border:1px solid {S.INPUT_BORDER};"
            f" border-radius:6px; color:{S.TEXT}; background:#fff; }}"
        )
        return e

    # ── state

    def range(self) -> tuple[date, date]:
        return self.d_from.date().toPython(), self.d_to.date().toPython()

    def _range_ok(self) -> bool:
        a, b = self.range()
        return a <= b and days_in(a, b) <= proof_service.MAX_RANGE_DAYS

    def _dates_changed(self) -> None:
        a, b = self.range()
        self._web = [(p, preview_export(p, a, b)) for p, _ in self._web]
        if self._phone:
            self._phone = (self._phone[0], preview_export(self._phone[0], a, b))
        self._refresh_all()

    def _refresh_all(self) -> None:
        a, b = self.range()
        n = days_in(a, b) if a <= b else 0
        S.set_chip(self.days_chip, f"{n} day{'s' if n != 1 else ''} · max {proof_service.MAX_RANGE_DAYS}",
                   "indigo" if self._range_ok() else "red")
        self._fill_web()
        self._fill_phone()
        self._fill_compare()
        self._fill_sheets()
        self._fill_tiles()
        self._fill_warning()
        self.import_btn.setEnabled(not self._busy and self._range_ok() and bool(self._web or self._phone))

    def _fill_web(self) -> None:
        z = self.z_web
        z.clear_body()
        bad = any(pv.kind != "web" or pv.error for _, pv in self._web)
        z.set_state(bool(self._web) and not bad, "Not a web export" if bad else None)
        for path, pv in self._web:
            if pv.error or pv.kind != "web":
                detail = pv.error or f"This looks like a {pv.kind} export"
            else:
                detail = f"{pv.covers() or '—'} · {pv.messages_in_range} messages · {pv.replies_in_range} replies"
            z.body.addWidget(_file_box(Path(path).name, detail))
        btn = _dashed_button("+ Add another .md" if self._web else "+ Add .md", "#9BD3AE", "#14632F")
        btn.clicked.connect(self._add_web)
        z.body.addWidget(btn)

    def _fill_phone(self) -> None:
        z = self.z_phone
        z.clear_body()
        if not self._phone:
            z.set_state(False)
            btn = _dashed_button("Choose .zip…", "#C7CDD6", S.TEXT_2)
            btn.clicked.connect(self._choose_phone)
            z.body.addWidget(btn)
            return
        path, pv = self._phone
        bad = bool(pv.error) or pv.kind != "phone"
        z.set_state(not bad, "Not a phone export" if bad else None)
        detail = pv.error or (f"{pv.files_total} files · covers {pv.covers()}" if pv.kind == "phone"
                              else f"This looks like a {pv.kind} export")
        box = _file_box(Path(path).name, detail)
        box.setCursor(Qt.PointingHandCursor)
        box.setToolTip("Click to choose another zip")
        box.mousePressEvent = lambda _e: self._choose_phone()
        z.body.addWidget(box)
        if not bad:
            a, b = self.range()
            kept = QLabel(f"Only {range_label(a, b)} is kept: {len(pv.files_in_range)} of {pv.files_total} files")
            kept.setWordWrap(True)
            kept.setStyleSheet(
                f"font:12px {S.FONT}; color:#8A4B08; background:#FEF6E7; border:none; border-radius:6px; padding:5px 8px;"
            )
            z.body.addWidget(kept)

    def _fill_compare(self) -> None:
        rows, total = self._register_rows
        same = self.range() == self._page_range
        hint = f"({rows} rows · {S.money(total)})" if same and rows else "(rows for these dates)"
        self.r_register.setText(f"Rows entered in the register\n{hint}")
        if self._excel:
            self.r_report.setText(f"A report Excel\n({Path(self._excel).name})")
            self.excel_btn.setText("Choose another Excel…")
        else:
            a, _ = self.range()
            self.r_report.setText(f"A report Excel\n(e.g. MATUMIZI YA {a:%d-%m-%Y}.xlsx)")
            self.excel_btn.setText("Choose Excel…")
        self.r_report.setEnabled(bool(self._excel))

    def _fill_tiles(self) -> None:
        msgs = max([pv.messages_in_range for _, pv in self._web if pv.kind == "web"]
                   + ([self._phone[1].messages_in_range] if self._phone else []) or [0])
        self.t_msgs.set(msgs if (self._web or self._phone) else "—")
        if self._phone and self._phone[1].kind == "phone":
            pv = self._phone[1]
            self.t_files.set(len(pv.files_in_range), pv.file_kinds() or " ")
        else:
            self.t_files.set("—", " ")

    def _previews(self) -> list[ExportPreview]:
        return [pv for _, pv in self._web] + ([self._phone[1]] if self._phone else [])

    def _fill_warning(self) -> None:
        """Say so when the exports stop before the chosen days (e.g. exported
        this morning, range = today): nothing would be found for them."""
        ends = export_ends(self._previews())
        a, b = self.range()
        self._ends = ends
        if ends is None or ends >= b:
            self.warn.hide()
            return
        last = f"{ends.day} {ends:%b}"
        if ends < a:
            self.warn_text.setText(
                f"These exports end on {last}: nothing on {range_label(a, b)} is in them. "
                "Export the group again later, or check an earlier day.")
            self.warn_btn.setText(f"Use {last}")
            self.warn_btn.show()
        else:
            missing = range_label(date.fromordinal(ends.toordinal() + 1), b)
            self.warn_text.setText(f"These exports end on {last}: {missing} is not in them yet.")
            self.warn_btn.hide()
        self.warn.show()

    def _use_export_end(self) -> None:
        ends = getattr(self, "_ends", None)
        if ends is None:
            return
        q = QDate(ends.year, ends.month, ends.day)
        self.d_from.blockSignals(True)
        self.d_from.setDate(q)
        self.d_from.blockSignals(False)
        self.d_to.setDate(q)  # refreshes previews and this warning
        if self.d_to.date() == q and self.range() != (ends, ends):
            self._dates_changed()

    # ── pick files

    def _add_web(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Web export (chat.md)", str(Path.home() / "Downloads"),
            "Web export (*.md *.zip *.txt);;All files (*)",
        )
        a, b = self.range()
        for p in paths:
            if p not in [w for w, _ in self._web]:
                self._web.append((p, preview_export(p, a, b)))
        self._refresh_all()

    def _choose_phone(self) -> None:
        if self._busy:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Phone export (Android zip with media)", str(Path.home() / "Downloads"),
            "Zip (*.zip);;All files (*)",
        )
        if path:
            a, b = self.range()
            self._phone = (path, preview_export(path, a, b))
            self._refresh_all()

    def _choose_excel(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Report Excel", str(Path.home() / "Downloads"), "Excel (*.xlsx *.xlsm);;All files (*)",
        )
        if path:
            self._excel = path
            self._fill_compare()
            self.r_report.setChecked(True)

    # ── paid sheets

    def _fill_sheets(self) -> None:
        if not self._sheets:
            self.sheets_label.setText("The Excel a payment paid (e.g. PKG AND CNL): each block is matched to "
                                      "its confirmation, each line to its register row.")
        else:
            self.sheets_label.setText(" · ".join(x["name"] for x in self._sheets))
        self.sheet_clear_btn.setVisible(bool(self._sheets))

    def _add_sheet_file(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Paid Excel", str(Path.home() / "Downloads"), "Excel (*.xlsx *.xlsm);;All files (*)")
        for p in paths:
            if p not in [x.get("path") for x in self._sheets]:
                self._sheets.append({"name": Path(p).name, "path": p, "blocks": None, "text": None})
        self._fill_sheets()

    def _add_sheet_paste(self) -> None:
        from tahmeed.ui.accountant.proof.paid_sheet_dialog import PaidSheetDialog

        a, b = self.range()
        dlg = PaidSheetDialog(a, b, defer=True, parent=self)
        if dlg.exec() and dlg.result:
            self._sheets.append(dlg.result)
            self._fill_sheets()

    def _clear_sheets(self) -> None:
        self._sheets = []
        self._fill_sheets()

    async def _save_sheets(self, a: date, b: date) -> list[str]:
        """Keep the paid sheets for the imported days; the names not kept, with why."""
        failed = []
        for x in self._sheets:
            try:
                await proof_service.create_paid_sheet(a, b, path=x.get("path"), text=x.get("text"),
                                                      blocks=x.get("blocks"), name=x["name"])
            except Exception as exc:  # noqa: BLE001 — the import itself stands
                failed.append(f"{x['name']} ({exc})")
        return failed

    # ── import

    def _step(self, key: str, text: str, state: str) -> None:
        tone = {"done": "green", "active": "blue", "pending": "grey", "failed": "red"}[state]
        S.set_chip(self._step_chips[key], ("✓ " if state == "done" else "") + text, tone)
        if state == "pending":
            self._step_chips[key].setStyleSheet(S.chip_css("grey").replace(S.TONES["grey"][1], S.MUTED))

    def _progress(self, frac: float) -> None:
        self._bar.setFixedWidth(int(self._track.width() * max(0.0, min(1.0, frac))))

    def _on_cancel(self) -> None:
        if self._busy:
            self._cancel = True
            self.note.setText("Stopping…")
            return
        self.reject()

    def _start_import(self) -> None:
        if self._busy or not self._range_ok():
            return
        from tahmeed.ui.async_utils import schedule_coro

        self._busy = True
        self._cancel = False
        self.import_btn.setEnabled(False)
        for w in (self.d_from, self.d_to, self.lookback, self.scan_on, self.excel_btn,
                  self.sheet_file_btn, self.sheet_paste_btn, self.sheet_clear_btn):
            w.setEnabled(False)
        schedule_coro(self._import())

    async def _import(self) -> None:
        a, b = self.range()
        paths = [p for p, pv in self._web if pv.kind == "web" and not pv.error]
        if self._phone and self._phone[1].kind == "phone" and not self._phone[1].error:
            paths.append(await self._trimmed_phone(a, b))
        if not paths:
            self._fail("No usable export selected.")
            return
        try:
            await self._send(paths, a, b)
        finally:
            if self._tmp:
                shutil.rmtree(self._tmp, ignore_errors=True)
                self._tmp = ""

    async def _trimmed_phone(self, a: date, b: date) -> str:
        """The phone zip with only the chosen days' files (plus the day before
        for the look-back); the original when it is small or trimming fails."""
        path = self._phone[0]
        self._tmp = tempfile.mkdtemp(prefix="tahmeed-proof-")
        out = Path(self._tmp) / Path(path).name
        self._step("upload", "Preparing zip", "active")
        try:
            kept = await asyncio.to_thread(
                trim_phone_export, path, a, b, out, lookback_days=1 if self.lookback.isChecked() else 0)
        except Exception:  # noqa: BLE001 — the whole zip still works
            kept = None
        return str(out) if kept is not None else path

    async def _send(self, paths: list[str], a: date, b: date) -> None:
        from tahmeed.services.chunked_transfer import TransferProgress, stage_files

        # The report Excel first: if the server refuses it (e.g. no lines on
        # these dates) nothing is imported and the dialog says why.
        report_id = ""
        if self._excel and self.r_report.isChecked():
            self._step("upload", "Upload report Excel", "active")
            try:
                ids, _up = await stage_files([self._excel], progress=None)
                if not ids:
                    raise RuntimeError("The server does not accept chunked uploads.")
                # Lines with no date or no description: fixed or skipped first.
                from tahmeed.ui.accountant.proof.report_problems import review_problems

                preview = await proof_service.preview_report(ids[0], a, b)
                fixes = await review_problems(list(preview.get("problems") or []), a, parent=self)
                if fixes is None:
                    self._step("upload", "Upload", "failed")
                    self._fail("Import cancelled at the report Excel's lines to check. Nothing was imported.")
                    return
                report = await proof_service.create_report(ids[0], a, b, fixes=fixes)
                report_id = str(report.get("_id") or "")
            except Exception as exc:  # noqa: BLE001
                self._step("upload", "Upload", "failed")
                self._fail(f"Report Excel not used: {exc}. Nothing was imported — "
                           "pick the dates the Excel covers (a MATUMIZI file holds the day before its date).")
                return

        total = sum(Path(p).stat().st_size for p in paths)

        def on_progress(snap) -> None:
            done = snap.bytes_done
            self._step("upload", f"Upload {_mb(done)} / {_mb(total)}", "active")
            self._progress(0.40 * (done / total if total else 1))

        self._step("upload", f"Upload {_mb(total)}", "active")
        progress = TransferProgress(bytes_total=total, files_total=len(paths), on_progress=on_progress)
        uploader = None
        try:
            ids, uploader = await stage_files(paths, progress=progress, should_cancel=lambda: self._cancel)
            if ids is None:
                raise RuntimeError("The server does not accept chunked uploads.")
            self._step("upload", f"Upload {_mb(total)}", "done")
            self._step("read", "Read messages", "active")
            self._progress(0.45)
            batch = await proof_service.create_batch(
                ids, a, b, lookback_hours=24 if self.lookback.isChecked() else 0,
                scan=self.scan_on.isChecked(),
            )
        except Exception as exc:  # noqa: BLE001
            if uploader is not None:
                try:
                    await uploader.discard_all()
                except Exception:  # noqa: BLE001
                    pass
            self._fail("Stopped." if self._cancel else f"Import failed: {exc}")
            return
        stats = batch.get("stats") or {}
        self._step("read", "Read messages", "done")
        stored = int(stats.get("files_stored") or 0)
        self._step("store", f"Store {stored} files", "done")
        self._progress(0.60)
        self.t_bills.set(stats.get("bills", "—"))
        self.t_pays.set(stats.get("payments", "—"))
        self.t_dupes.set(max(0, stored - int(stats.get("files_new") or 0)))
        if stats.get("messages_in_range") is not None:
            self.t_msgs.set(stats["messages_in_range"])

        # Matching does not wait for the scan: reply quotes, amounts and trucks
        # need none. The scan goes on in the background; the Proof page re-matches.
        prog = batch.get("scan_progress") or {}
        pending = int(prog.get("pending") or 0)
        if not self.scan_on.isChecked():
            self._step("scan", "Scan off", "done")
        elif pending:
            self._step("scan", f"Scanning {pending} in background", "active")
        else:
            self._step("scan", "No files to scan" if not prog.get("total") else "Already scanned", "done")
        self._progress(0.80)
        if self._cancel:
            self._finish(a, b, report_id)
            return
        self._step("match", "Match & check", "active")
        failed = await self._save_sheets(a, b) if self._sheets else []
        try:
            await proof_service.get_analysis(a, b, report_id=report_id or None, fresh=True)
        except Exception as exc:  # noqa: BLE001
            self._fail(f"Imported, but matching failed: {exc}")
            return
        self._step("match", "Match & check", "done")
        self._progress(1.0)
        if failed:
            QMessageBox.warning(self, "Paid sheets", "Imported, but these paid sheets were not kept:\n"
                                + "\n".join(failed) + "\n\nAdd them again from the payment's panel.")
        self._finish(a, b, report_id)

    def _fail(self, text: str) -> None:
        self._busy = False
        self.note.setText(text)
        self.note.setStyleSheet(f"color:#9B1C1C; font:12px {S.FONT}; background:transparent; border:none;")
        for w in (self.d_from, self.d_to, self.lookback, self.scan_on, self.excel_btn,
                  self.sheet_file_btn, self.sheet_paste_btn, self.sheet_clear_btn):
            w.setEnabled(True)
        self._refresh_all()

    def _finish(self, a: date, b: date, report_id: str) -> None:
        self._busy = False
        self.imported.emit(a, b, report_id)
        self.accept()


__all__ = ["UploadDialog"]
