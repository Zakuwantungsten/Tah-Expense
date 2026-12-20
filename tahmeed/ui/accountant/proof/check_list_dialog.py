"""Check a paid list against chat confirmations, then link it (highlight one
or more confirmations, right-click → "Check against paid list…").

1. Upload the Excel or paste the trucks and amounts the confirmations paid.
2. The list's total is set against the payments' total (several highlighted
   confirmations count as one payment).
3. Pick what the list paid for: one or more descriptions (PARKING, PARKING
   KURASIN…). Only entries with those are matched; the same truck under
   another description is offered by hand, never taken on its own.
4. Each line is looked up among the entries around the payments (see
   ``check_list``): found, already here, linked to another confirmation
   (moves here), several to choose from, another amount, another
   description, or missing. Each line shows the entry it was found against
   and where it sits (register or report, sheet day, S/N); untick a line
   found by mistake.
5. The desk settles what is flagged (pick an entry or skip the line), then
   Link — after a warning that lists the moves, the missing lines and any
   difference — or Discard.
6. The moves are made first (each other confirmation keeps its other
   entries; one left with none goes back to Unlinked chat), then all the
   confirmations are linked, as one group, to their entries plus the
   list's, and the list is kept with them (Paid sheet).
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from tahmeed.services import proof_service
from tahmeed.ui.accountant.proof import style as S
from tahmeed.ui.accountant.proof.check_list import (
    SKIP,
    LineCheck,
    ListLine,
    check_lines,
    chosen_status,
    description_counts,
    duplicate_choices,
    keep_choices,
    lines_from_blocks,
    link_state,
    plan_links,
    position,
    set_ticked,
)

# status → (chip text, tone)
_STATUS = {
    "link": ("Link", "green"),
    "already": ("Already here", "grey"),
    "move": ("Move here", "amber"),
    "skip": ("Skip", "grey"),
    "missing": ("Not in register", "red"),
    "undecided": ("Choose", "amber"),
}
COLS = ("", "#", "Truck", "List TZS", "Status", "Found against (where it sits)")
TICK, NUM, TRUCK, AMOUNT, STATUS, ENTRY = range(6)
_PILL = (f"QPushButton {{ font:12px {S.FONT}; color:{S.TEXT_2}; background:#fff; border:1px solid {S.BORDER};"
         " border-radius:12px; padding:3px 10px; }"
         " QPushButton:hover { border-color:#9FC3E6; }"
         " QPushButton:checked { color:#0B4F86; background:#E3EEFA; border-color:#0B4F86; }")


def _short(day: str | None) -> str:
    try:
        d = date.fromisoformat(day or "")
    except ValueError:
        return day or ""
    return f"{d.day} {d:%b}"


def option_text(r: dict[str, Any], ref: Any, pays: dict[str, dict[str, Any]], *, other: bool = False) -> str:
    """One entry in a line's drop-down: what it is, where it sits, what holds it.
    ``other``: under a description the list was not picked for."""
    held = ""
    if link_state(r, ref) == "move":
        others = [pays.get(x) or {"ref": x} for x in r.get("payment_refs") or []]
        held = " — on " + ", ".join(f"{p['ref']}" + (f" ({p.get('payee')})" if p.get("payee") else "")
                                    for p in others)
    elif link_state(r, ref) == "this":
        held = " — already on this confirmation"
    truck = r.get("truck") or "—"
    return (f"{'Other description: ' if other else ''}{truck} · {(r.get('description') or '')[:40]}"
            f" · {S.money(r.get('amount'))}  [{position(r)}]{held}")


class KindsPopup(QFrame):
    """Every description around the payments, to tick (with a search box)."""

    def __init__(self, counts: list[tuple[str, int, int]], picked: set[str], on_toggle, parent: QWidget) -> None:
        super().__init__(parent, Qt.Popup)
        self.setObjectName("kinds")
        self.setStyleSheet(f"QFrame#kinds {{ background:#fff; border:1px solid {S.BORDER}; border-radius:8px; }}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)
        self.find = QLineEdit()
        self.find.setPlaceholderText("Find a description")
        self.find.setStyleSheet(f"QLineEdit {{ font:12px {S.FONT}; border:1px solid {S.INPUT_BORDER};"
                                " border-radius:5px; padding:4px 6px; }")
        self.find.textChanged.connect(self._filter)
        lay.addWidget(self.find)
        self.list = QListWidget()
        self.list.setStyleSheet(f"QListWidget {{ font:12px {S.FONT}; border:none; }}"
                                " QListWidget::item { padding:3px 2px; }")
        for k, n, hits in counts:
            it = QListWidgetItem(f"{k}  ·  {n} entr{'y' if n == 1 else 'ies'}"
                                 + (f" · {hits} of the list's trucks" if hits else ""))
            it.setData(Qt.UserRole, k)
            it.setFlags(Qt.ItemIsEnabled)  # a click anywhere on the line ticks (itemClicked)
            it.setCheckState(Qt.Checked if k in picked else Qt.Unchecked)
            self.list.addItem(it)
        self.list.itemClicked.connect(self._click)
        self._on_toggle = on_toggle
        lay.addWidget(self.list)
        self.setFixedSize(420, 320)

    def _filter(self, text: str) -> None:
        t = text.strip().upper()
        for i in range(self.list.count()):
            it = self.list.item(i)
            it.setHidden(bool(t) and t not in it.data(Qt.UserRole))

    def _click(self, it: QListWidgetItem) -> None:
        on = it.checkState() != Qt.Checked
        it.setCheckState(Qt.Checked if on else Qt.Unchecked)
        self._on_toggle(it.data(Qt.UserRole), on)


class CheckListDialog(QDialog):
    """See the module doc. ``payment``: the confirmation, or the highlighted
    confirmations (analysis payments), checked as one."""

    def __init__(self, payment: dict[str, Any] | list[dict[str, Any]], *,
                 payments: list[dict[str, Any]] | None = None,
                 report_id: str | None = None, sheet: Any = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setModal(True)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        sel = [payment] if isinstance(payment, dict) else list(payment)
        self._sel = list({p["ref"]: p for p in sel}.values())
        self._pay = self._sel[0]
        self._refs = [p["ref"] for p in self._sel]
        self._ref = self._refs[0]
        self._amount = round(sum(float(p.get("amount") or 0) for p in self._sel), 2)
        self._pays = {p["ref"]: p for p in payments or []}
        for p in self._sel:
            self._pays.setdefault(p["ref"], p)
        self._kinds: set[str] = set()  # what the list paid for: never remembered
        self._report_id = report_id
        self._sheet = sheet
        self._rows: list[dict[str, Any]] = []
        self._links: dict[str, dict[str, Any]] = {}
        self._checks: list[LineCheck] = []
        self._blocks: list[dict[str, Any]] = []
        self._source: dict[str, Any] = {}  # {"path": ...} or {"text": ...}: kept with the list
        self._busy = False
        self._filling = False
        self.result_payload: dict[str, Any] | None = None
        self._build()
        self._refresh()
        from tahmeed.ui.async_utils import schedule_coro

        schedule_coro(self._load())

    # ── build

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 20, 20, 20)
        panel = QFrame()
        panel.setObjectName("panel")
        panel.setMinimumSize(980, 640)
        panel.setStyleSheet("QFrame#panel { background:#fff; border-radius:10px; }")
        shadow = QGraphicsDropShadowEffect(panel)
        shadow.setBlurRadius(40)
        shadow.setOffset(0, 14)
        shadow.setColor(QColor(0, 0, 0, 60))
        panel.setGraphicsEffect(shadow)
        outer.addWidget(panel)
        root = QVBoxLayout(panel)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(8)

        p = self._pay
        top = QHBoxLayout()
        if len(self._sel) == 1:
            head = f"Check paid list · {self._ref} · TZS {S.money(self._amount)} → {p.get('payee') or '—'}"
        else:
            head = (f"Check paid list · {len(self._sel)} confirmations together · "
                    f"TZS {S.money(self._amount)}")
        top.addWidget(S.label(head, size=14, weight=700, wrap=True), 1)
        close = QPushButton("×")
        close.setFixedSize(26, 26)
        close.setCursor(Qt.PointingHandCursor)
        close.setStyleSheet(f"QPushButton {{ font:16px {S.FONT}; border:none; background:none; color:{S.MUTED}; }}")
        close.clicked.connect(self.reject)
        top.addWidget(close, 0, Qt.AlignTop)
        root.addLayout(top)
        if len(self._sel) == 1:
            when = f"{_short(p.get('day'))} {p.get('time') or ''}".strip()
            root.addWidget(S.label(" · ".join(x for x in (p.get("posted_by") or "", when) if x),
                                   size=11, color=S.MUTED))
        else:
            each = S.label("", size=12, color=S.TEXT_2, wrap=True)
            each.setTextFormat(Qt.RichText)
            each.setText(" + ".join(
                f"<b>{x['ref']}</b> {S.money(x.get('amount'))} → {x.get('payee') or '—'}"
                f" <span style='color:{S.MUTED}'>({_short(x.get('day'))} {x.get('time') or ''})</span>"
                for x in self._sel))
            root.addWidget(each)
        self.own_note = S.label("", size=12, color="#0B4F86", wrap=True)
        self.own_note.hide()
        root.addWidget(self.own_note)

        # the list: Excel, or pasted lines
        src = QHBoxLayout()
        src.setSpacing(8)
        self.paste = QPlainTextEdit()
        self.paste.setPlaceholderText("Paste the trucks and amounts (copied from Excel, or typed: T534 EGD 7000),"
                                      " one per line — then Read")
        self.paste.setFixedHeight(64)
        self.paste.setStyleSheet(f"QPlainTextEdit {{ font:12px {S.FONT}; border:1px solid {S.INPUT_BORDER};"
                                 " border-radius:6px; padding:4px; }")
        src.addWidget(self.paste, 1)
        btns = QVBoxLayout()
        btns.setSpacing(6)
        self.read_btn = S.primary_button("Read pasted", size=12, pad="5px 12px")
        self.read_btn.clicked.connect(self._read_paste)
        self.excel_btn = S.ghost_button("Excel…", size=12, pad="5px 12px")
        self.excel_btn.clicked.connect(self._read_excel)
        btns.addWidget(self.read_btn)
        btns.addWidget(self.excel_btn)
        src.addLayout(btns)
        root.addLayout(src)

        # what the list paid for (descriptions): matching looks only there
        self.kinds_row = QWidget()
        kr = QHBoxLayout(self.kinds_row)
        kr.setContentsMargins(0, 0, 0, 0)
        kr.setSpacing(6)
        kr.addWidget(S.label("This list paid for:", size=12, weight=600))
        self.pills = QHBoxLayout()
        self.pills.setSpacing(6)
        kr.addLayout(self.pills)
        self.more_btn = S.ghost_button("More descriptions…", size=12, pad="3px 10px")
        self.more_btn.clicked.connect(self._more_kinds)
        kr.addWidget(self.more_btn)
        self.clear_kinds = S.ghost_button("Any description", size=12, pad="3px 10px")
        self.clear_kinds.setToolTip("Match the list's trucks under every description")
        self.clear_kinds.clicked.connect(lambda: self.set_kinds(set()))
        kr.addWidget(self.clear_kinds)
        kr.addStretch(1)
        self.kinds_row.hide()
        root.addWidget(self.kinds_row)
        self.kinds_note = S.label("", size=11, color=S.MUTED, wrap=True)
        self.kinds_note.hide()
        root.addWidget(self.kinds_note)

        # totals and counts
        self.total_text = S.label("", size=13, weight=600, wrap=True)
        self.total_text.setTextFormat(Qt.RichText)
        root.addWidget(self.total_text)
        self.counts = S.label("", size=12, color=S.TEXT_2, wrap=True)
        self.counts.setTextFormat(Qt.RichText)
        root.addWidget(self.counts)

        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        S.style_table(self.table)
        self.table.verticalHeader().setDefaultSectionSize(32)
        self.table.setSelectionMode(QTableWidget.NoSelection)
        hdr = self.table.horizontalHeader()
        hdr.setStretchLastSection(True)
        for c, w in enumerate((30, 36, 110, 84, 170)):
            hdr.setSectionResizeMode(c, QHeaderView.Fixed)
            self.table.setColumnWidth(c, w)
        self.table.horizontalHeaderItem(TICK).setToolTip("Untick a line found against the wrong entry: "
                                                         "it is left out (and taken off if already linked)")
        self.table.cellClicked.connect(self._tick_cell)
        root.addWidget(self.table, 1)
        self.empty = S.label("Loading the entries around this payment…", size=12, color=S.MUTED, wrap=True)
        root.addWidget(self.empty)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.foot_note = S.label("", size=12, color=S.MUTED, wrap=True)
        foot.addWidget(self.foot_note, 1)
        discard = S.ghost_button("Discard", pad="6px 12px")
        discard.setToolTip("Close without linking anything")
        discard.clicked.connect(self.reject)
        self.ok = S.primary_button("Link", pad="6px 14px")
        self.ok.clicked.connect(self._submit)
        foot.addWidget(discard)
        foot.addWidget(self.ok)
        root.addLayout(foot)

    # ── data

    async def _load(self) -> None:
        """The entries dated around the payment, and (register) those of the
        reconciled day too (back-dated ones): one list, with their links."""
        # One look per payment day (several confirmations are mostly one day).
        by_day: dict[str, str] = {}
        for x in self._sel:
            by_day.setdefault(str(x.get("day") or ""), x["ref"])
        try:
            got = []
            for ref in by_day.values():
                got.append(await proof_service.candidates(ref, report_id=self._report_id))
            if self._sheet and not self._report_id:
                got.append(await proof_service.candidates(self._ref, sheet=self._sheet))
        except Exception as exc:  # noqa: BLE001
            self.empty.setText(f"Could not load the entries: {exc}")
            return
        rows: dict[str, dict[str, Any]] = {}
        for g in got:
            for r in g.get("rows") or []:
                if not str(r.get("id") or "").startswith("unsaved:"):
                    rows.setdefault(r["id"], r)
            self._links.update(g.get("links") or {})
            gp = g.get("payment") or {}
            if gp.get("ref") in self._pays:
                self._pays[gp["ref"]] = {**self._pays[gp["ref"]], **gp}
        self._rows = list(rows.values())
        self.set_rows(self._rows, self._links)

    def set_rows(self, rows: list[dict[str, Any]], links: dict[str, dict[str, Any]]) -> None:
        self._rows, self._links = rows, links
        mine = set(self._refs)
        own = [lk for lk in links.values() if mine & set(lk.get("payment_refs") or [])]
        own_ids = list(dict.fromkeys(i for lk in own for i in lk.get("row_ids") or []))
        by_id = {r["id"]: r for r in rows}
        if own_ids:
            n = len(own_ids)
            total = sum(float((by_id.get(i) or {}).get("amount") or 0) for i in own_ids)
            who = "Already" if len(self._sel) == 1 else "Together already"
            joined = f" ({len(own)} groups: joined into one)" if len(own) > 1 else ""
            self.own_note.setText(f"{who} linked to {n} entr{'y' if n == 1 else 'ies'} ({S.money(total)}){joined}:"
                                  " the list's entries are added to them.")
            self.own_note.show()
        self.empty.setText("Paste the list or choose its Excel." if not self._checks else "")
        self.empty.setVisible(not self._checks)
        self._fill_kinds()
        if self._blocks:
            self.set_blocks(self._blocks)

    def set_blocks(self, blocks: list[dict[str, Any]]) -> None:
        self._blocks = blocks
        self._recheck()
        self._fill_kinds()

    def _recheck(self) -> None:
        lines = lines_from_blocks(self._blocks)
        new = check_lines(lines, self._rows, self._refs, self._pay.get("day"), self._kinds or None)
        self._checks = keep_choices(new, self._checks) if self._checks else new
        self.empty.setVisible(not self._checks)
        self._fill()

    # ── what the list paid for

    def kind_counts(self) -> list[tuple[str, int, int]]:
        return description_counts(self._rows, lines_from_blocks(self._blocks))

    def set_kinds(self, kinds: set[str]) -> None:
        """Match only entries with these descriptions (none: every one)."""
        self._kinds = set(kinds)
        self._fill_kinds()
        if self._blocks:
            self._recheck()

    def _toggle_kind(self, kind: str, on: bool) -> None:
        self.set_kinds(self._kinds | {kind} if on else self._kinds - {kind})

    def _fill_kinds(self) -> None:
        while self.pills.count():
            w = self.pills.takeAt(0).widget()
            if w is not None:
                S.drop(w)
        counts = self.kind_counts()
        self.kinds_row.setVisible(bool(counts))
        if not counts:
            self.kinds_note.hide()
            return
        # The list's own descriptions (or the commonest), plus any picked.
        top = [k for k, _n, hits in counts if hits][:6] or [k for k, _n, _h in counts[:4]]
        top += [k for k in sorted(self._kinds) if k not in top]
        info = {k: (n, hits) for k, n, hits in counts}
        for k in top:
            n, hits = info.get(k, (0, 0))
            b = QPushButton(f"{k} · {hits}" if hits else k)
            b.setCheckable(True)
            b.setChecked(k in self._kinds)
            b.setCursor(Qt.PointingHandCursor)
            b.setStyleSheet(_PILL)
            b.setToolTip(f"{n} entr{'y' if n == 1 else 'ies'} around the payment"
                         + (f", {hits} of them for the list's trucks" if hits else ""))
            b.setProperty("kind", k)
            b.toggled.connect(lambda on, kk=k: self._toggle_kind(kk, on))
            self.pills.addWidget(b)
        rest = len(counts) - len([k for k in top if k in info])
        self.more_btn.setText(f"More descriptions ({rest})…" if rest > 0 else "All descriptions…")
        self.clear_kinds.setVisible(bool(self._kinds))
        if self._kinds:
            self.kinds_note.setText("Only entries with " + ", ".join(sorted(self._kinds)) + " are matched. "
                                    "A truck found only under another description is flagged for you to pick.")
        else:
            self.kinds_note.setText("Pick what the list paid for (one or more): until then every description "
                                    "is matched.")
        self.kinds_note.show()

    def kind_buttons(self) -> list[QPushButton]:
        return [self.pills.itemAt(i).widget() for i in range(self.pills.count())]

    def _more_kinds(self) -> None:
        pop = KindsPopup(self.kind_counts(), self._kinds, self._toggle_kind, self)
        pop.move(self.more_btn.mapToGlobal(QPoint(0, self.more_btn.height() + 4)))
        pop.show()
        pop.find.setFocus()

    def _read_paste(self) -> None:
        text = self.paste.toPlainText().strip()
        if not text:
            return
        self._source = {"text": text}
        self._read(text=text)

    def _read_excel(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "The paid list (Excel)", "",
                                              "Excel (*.xlsx *.xlsm *.xls);;All files (*)")
        if not path:
            return
        self._source = {"path": path}
        self._read(path=path)

    def _read(self, *, path: str | None = None, text: str | None = None) -> None:
        from tahmeed.ui.async_utils import schedule_coro

        self.empty.setText("Reading the list…")
        self.empty.show()
        self.read_btn.setEnabled(False)
        self.excel_btn.setEnabled(False)
        schedule_coro(self._do_read(path=path, text=text))

    async def _do_read(self, *, path: str | None, text: str | None) -> None:
        try:
            blocks = await proof_service.read_paid_sheet(path=path, text=text)
        except Exception as exc:  # noqa: BLE001
            self.empty.setText(f"Could not read the list: {exc}")
            return
        finally:
            self.read_btn.setEnabled(True)
            self.excel_btn.setEnabled(True)
        if not any(b.get("lines") for b in blocks):
            self.empty.setText("No truck lines found. One line per truck: T534 EGD 7000")
            return
        self.empty.hide()
        self._checks = []  # a new list: nothing chosen on it yet
        self.set_blocks(blocks)

    # ── the table

    def _fill(self) -> None:
        t = self.table
        self._filling = True
        t.setRowCount(0)
        t.setRowCount(len(self._checks))
        for i, c in enumerate(self._checks):
            tick = QTableWidgetItem()
            tick.setFlags(Qt.ItemIsEnabled)  # a click anywhere in the cell ticks (_tick_cell)
            t.setItem(i, TICK, tick)
            t.setItem(i, NUM, QTableWidgetItem(str(i + 1)))
            t.setItem(i, TRUCK, QTableWidgetItem(c.line.truck))
            amt = QTableWidgetItem(S.money(c.line.amount) if c.line.amount is not None else "—")
            amt.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            t.setItem(i, AMOUNT, amt)
            chip_cell = QWidget()
            lay = QHBoxLayout(chip_cell)
            lay.setContentsMargins(6, 0, 6, 0)
            lay.addWidget(S.chip("", "grey"))
            lay.addStretch()
            t.setCellWidget(i, STATUS, chip_cell)
            if c.status == "missing":
                where = "these payments" if len(self._sel) > 1 else "this payment"
                miss = QTableWidgetItem(f"No entry for this truck around {where} — omitted from the register?")
                miss.setForeground(QColor("#9B1C1C"))
                t.setItem(i, ENTRY, miss)
                t.removeCellWidget(i, ENTRY)
            else:
                t.setItem(i, ENTRY, QTableWidgetItem(""))
                t.setCellWidget(i, ENTRY, self._combo(i, c))
        self._filling = False
        self._refresh()

    def _combo(self, i: int, c: LineCheck) -> QComboBox:
        box = QComboBox()
        box.setStyleSheet(f"QComboBox {{ font:12px {S.FONT}; border:1px solid {S.INPUT_BORDER};"
                          " border-radius:4px; padding:1px 6px; background:#fff; }")
        box.addItem(f"— choose ({c.why}) —" if c.why else "— choose —", None)
        for r in c.options:
            box.addItem(option_text(r, self._refs, self._pays, other=r["id"] in c.others), r["id"])
        box.addItem("Skip this line (do not link it)", SKIP)
        box.setCurrentIndex(max(0, box.findData(c.choice)) if c.choice is not None else 0)
        box.setToolTip("\n".join(option_text(r, self._refs, self._pays, other=r["id"] in c.others)
                                 for r in c.options))
        box.currentIndexChanged.connect(lambda _=0, k=i, b=box: self._chose(k, b.currentData()))
        return box

    def _chose(self, i: int, value: Any) -> None:
        if self._filling:
            return
        c = self._checks[i]
        if value == SKIP and c.choice not in (None, SKIP):
            c.prev = c.choice
        c.choice = value
        c.manual = True
        self._refresh()

    def _tick_cell(self, row: int, col: int) -> None:
        if col != TICK or not 0 <= row < len(self._checks):
            return
        c = self._checks[row]
        if c.status == "missing":
            return
        if c.choice is None or (c.choice == SKIP and c.prev in (None, SKIP)):
            box = self.table.cellWidget(row, ENTRY)
            if isinstance(box, QComboBox):
                box.showPopup()  # nothing to tick back to: pick the entry
            return
        self.tick(row, not c.ticked)

    def tick(self, i: int, on: bool) -> None:
        """Tick / untick line ``i`` (untick: leave it out, it was found by mistake)."""
        c = self._checks[i]
        set_ticked(c, on)
        box = self.table.cellWidget(i, ENTRY)
        if isinstance(box, QComboBox):
            self._filling = True
            box.setCurrentIndex(max(0, box.findData(c.choice)) if c.choice is not None else 0)
            self._filling = False
        self._refresh()

    def choose(self, i: int, value: str | None) -> None:
        """Pick line ``i``'s entry (row id or SKIP), as the drop-down does."""
        box = self.table.cellWidget(i, ENTRY)
        if isinstance(box, QComboBox):
            box.setCurrentIndex(box.findData(value))
        else:
            self._chose(i, value)

    # ── totals, flags, the Link button

    def statuses(self) -> list[str]:
        return [chosen_status(c, self._refs) for c in self._checks]

    def _refresh(self) -> None:
        st = self.statuses()
        for i, s in enumerate(st):
            c = self._checks[i]
            cell = self.table.cellWidget(i, STATUS)
            if cell is not None:
                lab = cell.layout().itemAt(0).widget()
                text, tone = _STATUS[s]
                if s == "undecided":
                    text = "Choose: " + {"amount": "amount", "other": "other desc."}.get(c.status, "which")
                elif s == "skip" and c.prev not in (None, SKIP):
                    text = "Unticked"
                elif c.choice in c.others and s in ("link", "move"):
                    text += " · other desc."
                S.set_chip(lab, text, tone)
            tick = self.table.item(i, TICK)
            if tick is not None:
                if c.status == "missing":
                    tick.setData(Qt.CheckStateRole, None)
                else:
                    tick.setCheckState(Qt.Checked if c.ticked else Qt.Unchecked)
                tick.setToolTip("Untick if it was found against the wrong entry" if c.ticked
                                else "Pick the entry in the drop-down" if c.choice is None
                                else "Tick to link it again")
            grey = QColor(S.MUTED) if s in ("skip", "missing") else QColor(S.TEXT)
            for col in (NUM, TRUCK, AMOUNT):
                it = self.table.item(i, col)
                if it is not None:
                    it.setForeground(grey)
        lines = [c.line for c in self._checks]
        list_total = round(sum(x.amount or 0 for x in lines), 2)
        pay_word = "payment" if len(self._sel) == 1 else f"{len(self._sel)} payments together"
        if not lines:
            self.total_text.setText(f"{pay_word.capitalize()} <b>{S.money(self._amount)}</b> · "
                                    f"paste or upload the list {'it' if len(self._sel) == 1 else 'they'} paid")
            self.counts.setText("")
        else:
            diff = round(self._amount - list_total, 2)
            verdict = (f"<span style='color:#14632F'>✓ the list adds up to the {pay_word}</span>" if abs(diff) < 1
                       else f"<span style='color:#8A4B08'>⚠ list {'short' if diff > 0 else 'over'} by "
                            f"{S.money(abs(diff))}</span>")
            self.total_text.setText(f"List {len(lines)} line{'s' if len(lines) != 1 else ''} · "
                                    f"<b>{S.money(list_total)}</b> · {pay_word} <b>{S.money(self._amount)}</b> · "
                                    f"{verdict}")
            n = {k: st.count(k) for k in _STATUS}
            parts = [f"{n['link']} to link", f"{n['already']} already here"]
            if n["move"]:
                parts.append(f"<span style='color:#8A4B08'>{n['move']} to move from another confirmation</span>")
            if n["undecided"]:
                parts.append(f"<b style='color:#8A4B08'>{n['undecided']} to choose</b>")
            if n["skip"]:
                parts.append(f"{n['skip']} skipped / unticked")
            if n["missing"]:
                parts.append(f"<span style='color:#9B1C1C'>{n['missing']} not in the register</span>")
            self.counts.setText(" · ".join(parts))
        why = self.blocked_reason()
        plan = self.plan() if not why else None
        adds = len(plan.new_rows) if plan else 0
        drops = len(plan.dropped) if plan else 0
        self.ok.setText(f"Link {adds} entr{'y' if adds == 1 else 'ies'}" if plan and adds
                        else f"Take off {drops}" if drops else "Link")
        self.ok.setEnabled(not why and not self._busy and plan is not None and bool(plan.row_ids)
                           and self.changes(plan))
        self.foot_note.setText(why or (self._entries_text(plan) if plan else ""))

    def changes(self, plan) -> bool:
        """Linking would change something (else Link stays off)."""
        if plan.new_rows or plan.dropped or plan.joined > 1:
            return True
        held = {r for lk in self._links.values() if set(lk.get("payment_refs") or []) & set(self._refs)
                for r in lk.get("payment_refs") or []}
        return bool(set(plan.refs) - held)

    def blocked_reason(self) -> str:
        if not self._checks:
            return ""
        st = self.statuses()
        if "undecided" in st:
            return f"Choose an entry (or Skip) for the {st.count('undecided')} flagged line(s) first."
        if duplicate_choices(self._checks):
            return "One entry is chosen for two lines: pick another, or skip one."
        # A move needs the other confirmation's whole group (an older server
        # does not send it): never risk dropping that group's other entries.
        for c in self._checks:
            r = c.chosen_row()
            if r is not None and link_state(r, self._refs) == "move" and r.get("link_id") not in self._links:
                return ("The server is older than this app: restart the backend before moving entries"
                        " from another confirmation (or skip those lines).")
        return ""

    def plan(self):
        by_id = {r["id"]: r for r in self._rows}
        return plan_links(self._checks, self._refs, self._links, by_id)

    def _entries_text(self, plan) -> str:
        by_id = {r["id"]: r for r in self._rows}
        total = round(sum(float((by_id.get(i) or {}).get("amount") or 0) for i in plan.row_ids), 2)
        paid = round(sum(float((self._pays.get(r) or {}).get("amount") or 0) for r in plan.refs), 2)
        diff = round(paid - total, 2)
        tail = "equal" if abs(diff) < 1 else f"{'short' if diff > 0 else 'over'} by {S.money(abs(diff))}"
        return (f"After linking: {len(plan.row_ids)} entries {S.money(total)} · paid {S.money(paid)} · {tail}")

    # ── link

    def warnings(self, plan) -> list[str]:
        """What the desk must see before linking."""
        out = []
        lines = [c.line for c in self._checks]
        list_total = round(sum(x.amount or 0 for x in lines), 2)
        if lines and abs(self._amount - list_total) >= 1:
            diff = self._amount - list_total
            what = "the payment is" if len(self._sel) == 1 else f"the {len(self._sel)} payments together are"
            out.append(f"The list adds up to {S.money(list_total)}, {what} {S.money(self._amount)}"
                       f" ({'short' if diff > 0 else 'over'} by {S.money(abs(diff))}).")
        if plan.joined > 1:
            out.append(f"These confirmations sit in {plan.joined} groups: they are joined into one.")
        if plan.dropped:
            gone = ", ".join(f"{r.get('truck') or '—'} {S.money(r.get('amount'))}" for r in plan.dropped[:10])
            out.append(f"Unticked, taken off and left unlinked: {gone}.")
        other = [c for c in self._checks if c.choice in c.others and c.chosen_row() is not None]
        if other:
            out.append(f"{len(other)} line(s) take an entry under another description: "
                       + ", ".join(f"{c.line.truck} ({c.chosen_row().get('description') or '—'})"
                                   for c in other[:8]) + ".")
        for u in plan.unlinks:
            refs = ", ".join(f"{r} ({(self._pays.get(r) or {}).get('payee') or '—'})" for r in u["refs"])
            trucks = ", ".join(f"{r.get('truck') or '—'} {S.money(r.get('amount'))}" for r in u["rows"])
            fate = ("it is left with no entries and goes back to Unlinked chat" if u["emptied"]
                    else f"it keeps its other {len(u['keep_ids'])} entr{'y' if len(u['keep_ids']) == 1 else 'ies'}")
            out.append(f"Move {trucks} from {refs}: {fate}.")
        missing = [c.line for c in self._checks if c.status == "missing"]
        if missing:
            listed = ", ".join(f"{x.truck} {S.money(x.amount)}" for x in missing[:10])
            more = f" and {len(missing) - 10} more" if len(missing) > 10 else ""
            out.append(f"{len(missing)} line(s) are not in the register and stay unlinked: {listed}{more}.")
        skipped = [c.line for c in self._checks if c.choice == SKIP]
        if skipped:
            out.append(f"{len(skipped)} line(s) skipped or unticked: "
                       + ", ".join(x.truck for x in skipped[:10]) + ".")
        diffs = [(c.line, c.chosen_row()) for c in self._checks
                 if c.chosen_row() is not None and c.line.amount is not None
                 and abs(float(c.chosen_row().get("amount") or 0) - c.line.amount) >= 1]
        for x, r in diffs[:10]:
            out.append(f"{x.truck}: list {S.money(x.amount)}, entry {S.money(r.get('amount'))} ({position(r)}).")
        return out

    def _submit(self) -> None:
        if self._busy or self.blocked_reason():
            return
        plan = self.plan()
        if not plan.row_ids:
            return
        warns = self.warnings(plan)
        if warns:
            from tahmeed.ui.dialogs.confirm_dialog import ask_confirm

            n = len(plan.new_rows)
            to = self._ref if len(self._sel) == 1 else f"the {len(self._sel)} confirmations"
            if not ask_confirm(self, title="Check paid list",
                               heading=f"Link {n} entr{'y' if n == 1 else 'ies'} to {to} anyway?",
                               body="\n".join(f"• {w}" for w in warns[:14]),
                               note="Discard closes without changing anything." if not plan.unlinks
                               else "The moves are kept in history with your name.",
                               accept_label="Proceed anyway", destructive=bool(plan.unlinks),
                               default_cancel=True):
                return
        from tahmeed.ui.async_utils import schedule_coro

        self._busy = True
        self.ok.setEnabled(False)
        self.ok.setText("Linking…")
        schedule_coro(self._do_submit(plan))

    async def _do_submit(self, plan) -> None:
        from tahmeed.ui.accountant.proof.actions import run_action

        reason = f"moved to {', '.join(self._refs)} by their paid list"
        try:
            for u in plan.unlinks:
                done = await run_action(
                    self, lambda u=u: proof_service.unlink(u["link_id"], u["row_ids"], u["refs"], reason,
                                                           keep_ids=u["keep_ids"], keep_refs=u["keep_refs"]),
                    reopen_rows=u["row_ids"] + u["keep_ids"], busy="Moving entries", done=None)
                if done is None:
                    return
            n = len(plan.new_rows)
            result = await run_action(
                self, lambda: proof_service.create_link(plan.row_ids, plan.refs,
                                                        note="linked from its paid list"),
                reopen_rows=plan.row_ids, busy="Linking the list",
                done=None if self._blocks else f"Linked {n} entr{'y' if n == 1 else 'ies'}")
            if result is None:
                return
            self.result_payload = result
            if self._blocks:
                # Kept as one block naming this confirmation: the analysis ties
                # it here even when its total is not the payment's.
                lines = [x for b in self._blocks for x in b.get("lines") or []]
                kept = [{"title": self._blocks[0].get("title") or f"Paid list · {self._ref}", "phone": None,
                         "total": None, "lines": lines}]
                days = sorted(str(x["day"]) for x in self._sel if x.get("day")) or [date.today().isoformat()]
                await run_action(
                    self, lambda: proof_service.create_paid_sheet(
                        days[0], days[-1], blocks=kept, payment_refs=list(self._refs),
                        message_id=(self._pay.get("message_ids") or [None])[0],
                        name=Path(self._source["path"]).name if self._source.get("path") else f"Paid list · {self._ref}",
                        path=self._source.get("path"), text=self._source.get("text")),
                    busy="Keeping the list", done=f"Linked {n} entr{'y' if n == 1 else 'ies'}")
            self.accept()  # linked: done, even if keeping the list failed (it said so)
        finally:
            self._busy = False
            if self.result() != QDialog.Accepted:
                self._refresh()


    def showEvent(self, e) -> None:  # noqa: N802
        """Centred on the app's window, and always fully on its screen."""
        super().showEvent(e)
        host = self.parentWidget().window() if self.parentWidget() else None
        screen = (host.screen() if host else None) or self.screen()
        if screen is None:
            return
        area = screen.availableGeometry()
        size = self.sizeHint().expandedTo(self.size()).boundedTo(area.size())
        self.resize(size)
        centre = host.frameGeometry().center() if host else area.center()
        x = min(max(centre.x() - size.width() // 2, area.left()), area.right() - size.width() + 1)
        y = min(max(centre.y() - size.height() // 2, area.top()), area.bottom() - size.height() + 1)
        self.move(x, y)


__all__ = ["CheckListDialog", "KindsPopup", "option_text"]
