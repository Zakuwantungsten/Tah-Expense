"""Full context of a transaction — the canvas "Context" screen (D10).

Register row facts, the payment proof and why it was linked; the
conversation around it (Linked only / ± 5 messages / Whole day); the files
with what the scan found outlined on the picture; and the history.
"""

from __future__ import annotations

import html
import re
from datetime import date, datetime
from typing import Any

from PySide6.QtCore import QEvent, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPixmap, QTransform
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from tahmeed.services import proof_service
from tahmeed.ui.accountant.proof import style as S
from tahmeed.ui.accountant.proof.proof_page import (
    PillButton,
    Thumb,
    cover_pixmap,
    filter_pill,
    open_proof_file,
    sentence,
    thumbnail,
)
from tahmeed.ui.accountant.proof.sheet_view import SheetView, is_sheet, read_sheets

_SENDER = "#6B4E16"
_HIT_BG = "#FFE58F"  # a search hit in a message
_COVERS: dict[tuple[str, int, int], QPixmap] = {}  # picture covers in bubbles (re-renders reuse them)
_COVERS_MAX = 300


def _squash(text: Any) -> str:
    """Lower case without spaces or commas: "t219elv" finds "T219 ELV", "300000" finds "300,000"."""
    return "".join(ch for ch in str(text or "").lower() if not ch.isspace() and ch != ",")


def search_pattern(query: str) -> re.Pattern[str] | None:
    """The query's letters with optional spaces / commas between them (case ignored)."""
    chars = _squash(query)
    if not chars:
        return None
    return re.compile(r"[\s,]*".join(re.escape(c) for c in chars), re.IGNORECASE)


def message_text(m: dict[str, Any]) -> str:
    """Everything a search looks at in a message."""
    q = m.get("quote") or {}
    parts = [m.get("sender"), m.get("body"), q.get("sender"), q.get("body"), *(m.get("file_names") or []),
             *(f.get("name") for f in m.get("files") or []), *(q.get("file_names") or []),
             *(p.get("ref") for p in m.get("payments") or [])]
    return " ".join(str(x) for x in parts if x)


def marked_html(text: str, *, hits: re.Pattern[str] | None = None, bold: list[str] = ()) -> str:
    """``text`` as HTML: the search hits on a yellow ground, ``bold`` strings in bold."""
    n = len(text)
    hit, strong = [False] * n, [False] * n
    if hits is not None:
        for mt in hits.finditer(text):
            for i in range(mt.start(), mt.end()):
                hit[i] = True
    for b in bold:
        if b:
            i = text.find(b)
            if i >= 0:
                for j in range(i, i + len(b)):
                    strong[j] = True
    out, i = [], 0
    while i < n:
        j = i
        while j < n and hit[j] == hit[i] and strong[j] == strong[i]:
            j += 1
        piece = html.escape(text[i:j]).replace("\n", "<br>")
        if strong[i]:
            piece = f"<b>{piece}</b>"
        if hit[i]:
            piece = f"<span style='background:{_HIT_BG};'>{piece}</span>"
        out.append(piece)
        i = j
    return "".join(out)
_KIND_LABEL = {"control_no": "Control no.", "amount": "TZS", "invoice_no": "Invoice", "truck": "Truck"}


def _day_title(day: str) -> str:
    try:
        d = date.fromisoformat(day)
    except (TypeError, ValueError):
        return day or ""
    return f"{d:%A} {d.day} {d:%B %Y}"


def _short_day(day: str) -> str:
    try:
        d = date.fromisoformat(day[:10])
    except (TypeError, ValueError):
        return day or ""
    return f"{d.day} {d:%b %Y}"


def _stamp(value: Any) -> str:
    if not value:
        return ""
    try:
        ts = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)
    if ts.tzinfo is not None:
        ts = ts.astimezone()
    return f"{ts.day} {ts:%b}"


def _kv(rows: list[tuple[str, str]]) -> QWidget:
    w = QWidget()
    w.setStyleSheet("background:transparent;")
    g = QGridLayout(w)
    g.setContentsMargins(0, 0, 0, 0)
    g.setHorizontalSpacing(10)
    g.setVerticalSpacing(5)
    g.setColumnMinimumWidth(0, 110)
    for i, (k, v) in enumerate(rows):
        key = S.label(k, color=S.MUTED)
        key.setFixedWidth(110)
        key.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        val = S.label(v or "—", wrap=True)
        val.setTextFormat(Qt.RichText)
        val.setTextInteractionFlags(Qt.TextSelectableByMouse)
        g.addWidget(key, i, 0)
        g.addWidget(val, i, 1)
    g.setColumnStretch(1, 1)
    return w


def _section(title: str, *, border: str = S.BORDER, title_color: str = S.TEXT) -> tuple[QFrame, QVBoxLayout]:
    f = S.card(border=border, radius=10, name="ctxCard")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(12, 12, 12, 12)
    lay.setSpacing(8)
    lay.addWidget(S.label(title, size=13, weight=700, color=title_color))
    return f, lay


class _ElidedTitle(QLabel):
    """h1 that gives way (elides) instead of widening the page."""

    def __init__(self) -> None:
        super().__init__()
        self.setStyleSheet(f"color:{S.TEXT}; font:700 19px {S.FONT}; background:transparent;")
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self._full = ""

    def setText(self, text: str) -> None:  # noqa: N802
        self._full = text
        self.setToolTip(text)
        self._elide()

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._elide()

    def sizeHint(self):  # noqa: D401
        hint = super().sizeHint()
        hint.setWidth(QFontMetrics(self.font()).horizontalAdvance(self._full) + 4)
        return hint

    def minimumSizeHint(self):  # noqa: N802
        hint = super().minimumSizeHint()
        hint.setWidth(120)
        return hint

    def _elide(self) -> None:
        super().setText(QFontMetrics(self.font()).elidedText(self._full, Qt.ElideRight, max(40, self.width())))

    def text(self) -> str:  # noqa: D401
        return self._full


class _ClickFrame(QFrame):
    """A quote: click it to go to the message it quotes."""

    clicked = Signal()

    def mousePressEvent(self, e) -> None:  # noqa: N802
        if e.button() == Qt.LeftButton:
            self.clicked.emit()
            e.accept()
            return
        super().mousePressEvent(e)


class ScanPreview(QLabel):
    """The selected file, contain-fit, with green boxes on what the scan found."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(210)
        self.setAlignment(Qt.AlignCenter)
        self.setStyleSheet(f"background:#fff; border:1px solid {S.BORDER}; border-radius:8px; color:{S.MUTED}; font:12px {S.FONT};")
        self._pm: QPixmap | None = None
        self._boxes: list[list[float]] = []
        self._rotation = 0

    def set_image(self, pm: QPixmap | None, boxes: list[list[float]], text: str = "") -> None:
        self._pm = pm
        self._boxes = boxes
        self._rotation = 0
        self.setText("" if pm else text)
        self.update()

    def rotate(self) -> None:
        if self._pm is None:
            return
        self._rotation = (self._rotation + 90) % 360
        self.update()

    def paintEvent(self, e) -> None:  # noqa: N802
        super().paintEvent(e)
        if self._pm is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        pm = self._pm.transformed(QTransform().rotate(self._rotation)) if self._rotation else self._pm
        area = self.rect().adjusted(1, 1, -1, -1)
        scaled = pm.size().scaled(area.size(), Qt.KeepAspectRatio)
        target = QRect(0, 0, scaled.width(), scaled.height())
        target.moveCenter(area.center())
        p.drawPixmap(target, pm)
        if not self._rotation:
            p.setPen(QPen(QColor(S.GREEN), 2))
            p.setBrush(Qt.NoBrush)
            for x, y, w, h in self._boxes:
                p.drawRoundedRect(
                    int(target.x() + x * target.width()) - 2, int(target.y() + y * target.height()) - 2,
                    int(w * target.width()) + 4, int(h * target.height()) + 4, 3, 3,
                )
        p.end()



def confirmation_parts(m: dict[str, Any]) -> list[tuple[str, str]] | None:
    """A message holding several confirmations, cut into one part each:
    ``(label, text)``; the words before the first one come first, unlabelled.
    ``None`` when it holds one (or the server gave no positions)."""
    body = m.get("body") or ""
    pays = [p for p in m.get("payments") or [] if isinstance(p.get("start"), int)]
    if len(pays) < 2:
        return None
    pays.sort(key=lambda p: p["start"])
    out: list[tuple[str, str]] = []
    if body[:pays[0]["start"]].strip():
        out.append(("", body[:pays[0]["start"]]))
    n = len(pays)
    for i, p in enumerate(pays):
        nxt = pays[i + 1]["start"] if i + 1 < n else len(body)
        ref = str(p.get("ref") or "")
        ref = "no ref" if ref.startswith("NOREF-") else ref
        amount = p.get("amount")
        money = f" · TZS {float(amount):,.0f}" if amount is not None else ""
        out.append((f"{i + 1} of {n} · {ref}{money}", body[p["start"]:nxt]))
    return out


class ContextView(QWidget):
    """The full context of a proof. ``compact``: the conversation alone (the
    pane beside a link dialog): every confirmation is a payment bubble, and
    clicking one emits ``payment_clicked`` with its refs."""

    back = Signal()
    payment_clicked = Signal(list)  # refs of the confirmation(s) clicked (compact)

    def __init__(self, parent: QWidget | None = None, *, compact: bool = False) -> None:
        super().__init__(parent)
        self._compact = compact
        self._pending_flash = ""
        self.setStyleSheet(f"background:{S.PAGE_BG};")
        self._token = 0
        self._mode = "day" if compact else "around"
        self._day_msgs: list[dict[str, Any]] = []
        self._extra_msgs: dict[str, dict[str, Any]] = {}
        self._anchor = ""
        self._bill_ids: set[str] = set()
        self._pay_msg_ids: set[str] = set()
        self._payments: list[dict[str, Any]] = []
        self._register: dict[str, Any] = {}
        self._files: list[dict[str, Any]] = []
        self._current_file: dict[str, Any] | None = None
        self._tx_id: str | None = None
        self._day = ""
        self._link: dict[str, Any] = {}
        self._history_local: list[tuple[str, str]] = []
        self._build()
        from tahmeed.ui.accountant.proof.events import proof_events

        proof_events.changed.connect(self._on_changed)

    # ── build

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(scroll)
        body = QWidget()
        body.setStyleSheet(f"background:{S.PAGE_BG};")
        scroll.setWidget(body)
        root = QVBoxLayout(body)
        root.setContentsMargins(*((0, 0, 0, 0) if self._compact else (20, 16, 20, 16)))
        root.setSpacing(12)

        head_w = QWidget()  # hidden in compact mode (its chips are never top-level)
        head_w.setStyleSheet("background:transparent;")
        head = QHBoxLayout(head_w)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(10)
        back = S.ghost_button("← Back", pad="6px 12px")
        back.clicked.connect(self.back)
        head.addWidget(back)
        self.crumb = S.label("Proof ·", size=13, color=S.MUTED)
        head.addWidget(self.crumb)
        self.title = _ElidedTitle()
        head.addWidget(self.title)
        self.status_chip = S.chip("", "green")
        self.verified_chip = S.chip("", "blue")
        head.addWidget(self.status_chip)
        head.addWidget(self.verified_chip)
        head.addStretch()
        self.download_all_btn = S.ghost_button("Download all files", pad="7px 12px")
        self.download_all_btn.clicked.connect(self._download_all)
        self.pack_btn = S.ghost_button("Proof pack PDF", pad="7px 12px")
        self.pack_btn.clicked.connect(self._pack)
        head.addWidget(self.download_all_btn)
        head.addWidget(self.pack_btn)
        self.change_btn = S.primary_button("Change link", pad="7px 14px")
        self.change_btn.clicked.connect(self._change_link)
        head.addWidget(self.change_btn)
        root.addWidget(head_w)

        cols = QHBoxLayout()
        cols.setSpacing(12)
        cols.setAlignment(Qt.AlignTop)

        # left: facts
        left = QVBoxLayout()
        left.setSpacing(12)
        self.reg_card, self.reg_lay = _section("Register row")
        self.pay_card, self.pay_lay = _section("Payment proof", border="#CFE9D8", title_color="#14632F")
        self.why_card, self.why_lay = _section("Why linked")
        for c in (self.reg_card, self.pay_card, self.why_card):
            left.addWidget(c)
        left.addStretch()
        lw = QWidget()
        lw.setStyleSheet("background:transparent;")
        lw.setLayout(left)
        lw.setMaximumWidth(320)
        lw.setMinimumWidth(280)
        cols.addWidget(lw, 1, Qt.AlignTop)

        # middle: conversation
        conv = S.card(radius=10, name="convCard")
        cl = QVBoxLayout(conv)
        cl.setContentsMargins(1, 1, 1, 1)
        cl.setSpacing(0)
        top = QWidget()
        top.setObjectName("convTop")
        top.setStyleSheet(f"QWidget#convTop {{ background:transparent; border-bottom:1px solid {S.BORDER}; }}")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(12, 10, 12, 10)
        if not self._compact:
            tl.addWidget(S.label("Conversation", size=13, weight=700))
        tl.addStretch()
        self._mode_pills: dict[str, PillButton] = {}
        for key, text in (("linked", "Linked only"), ("around", "± 5 messages"), ("day", "Whole day")):
            p = filter_pill(text)
            p.clicked.connect(lambda _=False, k=key: self._set_mode(k))
            tl.addWidget(p)
            self._mode_pills[key] = p
        cl.addWidget(top)
        sbar = QWidget()
        sbar.setObjectName("convSearch")
        sbar.setStyleSheet(f"QWidget#convSearch {{ background:transparent; border-bottom:1px solid {S.BORDER}; }}")
        sl = QHBoxLayout(sbar)
        sl.setContentsMargins(12, 6, 12, 6)
        sl.setSpacing(6)
        self.conv_search = QLineEdit()
        self.conv_search.setPlaceholderText("Search the chat: name, truck, phone, amount, ref…")
        self.conv_search.setClearButtonEnabled(True)
        self.conv_search.setToolTip("Searches the whole day. Enter: next · Shift+Enter: previous")
        self.conv_search.setStyleSheet(
            f"QLineEdit {{ font:12px {S.FONT}; padding:4px 8px; border:1px solid {S.INPUT_BORDER};"
            f" border-radius:6px; background:#fff; color:{S.TEXT}; }}")
        self.conv_search.installEventFilter(self)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(250)
        self._search_timer.timeout.connect(self._run_search)
        self.conv_search.textChanged.connect(lambda _t: self._search_timer.start())
        sl.addWidget(self.conv_search, 1)
        self.hit_count = S.label("", size=11, color=S.MUTED)
        sl.addWidget(self.hit_count)
        self.prev_hit = S.ghost_button("↑", size=12, pad="2px 8px")
        self.next_hit = S.ghost_button("↓", size=12, pad="2px 8px")
        self.prev_hit.setToolTip("Previous (Shift+Enter)")
        self.next_hit.setToolTip("Next (Enter)")
        self.prev_hit.clicked.connect(lambda: self._step_hit(-1))
        self.next_hit.clicked.connect(lambda: self._step_hit(1))
        for b in (self.prev_hit, self.next_hit):
            b.setEnabled(False)
            sl.addWidget(b)
        cl.addWidget(sbar)
        self._query = ""
        self._hits: list[str] = []
        self._hit_index = -1
        self.conv_area = QScrollArea()
        self.conv_area.setWidgetResizable(True)
        self.conv_area.setFrameShape(QFrame.NoFrame)
        self.conv_area.setMinimumHeight(300 if self._compact else 520)
        self.conv_area.setStyleSheet("QScrollArea { background:#FAFBFC; border:none; }")
        cl.addWidget(self.conv_area, 1)
        cols.addWidget(conv, 2)

        # right: files
        files, fl = _section("Files")
        files.setMaximumWidth(420)
        files.setMinimumWidth(340)
        hdr = fl.itemAt(0).widget()
        fl.removeWidget(hdr)
        hrow = QHBoxLayout()
        hrow.setSpacing(8)
        hrow.addWidget(hdr)
        self.files_count = S.label("", color=S.MUTED)
        hrow.addWidget(self.files_count)
        hrow.addStretch()
        fl.insertLayout(0, hrow)
        fl.setSpacing(10)
        self.preview = ScanPreview()
        # A picture (with what the scan found), or a spreadsheet read in place.
        self.sheet = SheetView()
        self.sheet.setFixedHeight(260)
        self.preview_stack = QStackedWidget()
        self.preview_stack.addWidget(self.preview)
        self.preview_stack.addWidget(self.sheet)
        self.preview_stack.setFixedHeight(260)
        fl.addWidget(self.preview_stack)
        self.sheet_note = S.label("", size=11, color=S.MUTED, wrap=True)
        self.sheet_note.hide()
        fl.addWidget(self.sheet_note)
        acts = QHBoxLayout()
        acts.setSpacing(6)
        self.open_btn = S.ghost_button("Open", size=12, pad="5px 10px")
        self.rotate_btn = S.ghost_button("Rotate", size=12, pad="5px 10px")
        self.download_btn = S.ghost_button("Download", size=12, pad="5px 10px")
        self.rescan_btn = S.ghost_button("Re-scan", size=12, pad="5px 10px")
        self.open_btn.clicked.connect(self._open_file)
        self.rotate_btn.clicked.connect(self.preview.rotate)
        self.download_btn.clicked.connect(self._download_file)
        self.rescan_btn.clicked.connect(self._rescan_file)
        for b in (self.open_btn, self.rotate_btn, self.download_btn, self.rescan_btn):
            acts.addWidget(b)
        acts.addStretch()
        fl.addLayout(acts)
        found = QFrame()
        found.setObjectName("found")
        found.setStyleSheet(f"QFrame#found {{ background:{S.HEAD_BG}; border:none; border-radius:8px; }}")
        fo = QVBoxLayout(found)
        fo.setContentsMargins(10, 8, 10, 8)
        fo.setSpacing(4)
        fo.addWidget(S.label("Found by scan", size=11, color=S.MUTED))
        self.found_grid = QGridLayout()
        self.found_grid.setHorizontalSpacing(8)
        self.found_grid.setVerticalSpacing(4)
        fo.addLayout(self.found_grid)
        fl.addWidget(found)
        self.strip = QHBoxLayout()
        self.strip.setSpacing(6)
        fl.addLayout(self.strip)
        fl.addStretch()
        cols.addWidget(files, 1, Qt.AlignTop)
        root.addLayout(cols)

        hist, hl = _section("History")
        hl.setContentsMargins(12, 10, 12, 10)
        hl.setSpacing(6)
        self.history = QHBoxLayout()
        self.history.setSpacing(18)
        hl.addLayout(self.history)
        root.addWidget(hist)
        root.addStretch()
        if self._compact:  # the conversation alone
            for w in (head_w, lw, files, hist):
                w.hide()
            root.setStretchFactor(cols, 1)
        self._set_mode_pills(self._mode)

    # ── open

    def open_transaction(self, tx_id: str) -> None:
        from tahmeed.ui.async_utils import schedule_coro

        self._tx_id = tx_id
        self._reset("Loading…")
        schedule_coro(self._load_transaction(tx_id))

    def open_for(self, *, row: dict[str, Any] | None, payment: dict[str, Any] | None,
                 analysis: dict[str, Any]) -> None:
        """From the Proof page: a register row (by its transaction) or a payment."""
        if row and analysis.get("register_source") == "register" and ":" not in str(row["ids"][0]):
            self.open_transaction(str(row["ids"][0]))
            return
        from tahmeed.ui.async_utils import schedule_coro

        self._tx_id = None
        pays = {p["ref"]: p for p in analysis.get("payments") or []}
        bills = {b["id"]: b for b in analysis.get("bills") or []}
        links = {lk["id"]: lk for lk in analysis.get("links") or []}
        if row:
            payments = [pays[r] for r in row.get("payment_refs") or [] if r in pays]
            bill = bills.get(row.get("bill_id") or "")
            link = links.get(row.get("link_id") or "")
        else:
            payments = [payment] if payment else []
            bill = bills.get((payment or {}).get("bill_id") or "")
            link = links.get(((payment or {}).get("link_ids") or [""])[0])
        proof = {
            "day": (row or payment or {}).get("day") or analysis.get("range_from"),
            "register": {
                "description": (row or {}).get("description") or "", "amount": (row or {}).get("amount"),
                "truck": (row or {}).get("truck") or "", "payee": (row or {}).get("payee") or "",
            } if row else None,
            "row": row,
            "link": link,
            "payments": payments,
            "bill": bill,
        }
        self._reset("Loading…")
        self._token += 1
        schedule_coro(self._show(proof, self._token))

    def _reset(self, text: str) -> None:
        self.title.setText(text)
        self.crumb.setText("Proof ·")
        self.status_chip.hide()
        self.verified_chip.hide()
        # a new proof starts with no search
        self._search_timer.stop()
        self.conv_search.blockSignals(True)
        self.conv_search.clear()
        self.conv_search.blockSignals(False)
        self._query, self._hits, self._hit_index = "", [], -1
        self._show_hit_count()

    async def _load_transaction(self, tx_id: str) -> None:
        self._token += 1
        token = self._token
        try:
            proof = await proof_service.get_transaction_proof(tx_id)
        except Exception as exc:  # noqa: BLE001
            if token == self._token:
                self.title.setText("Could not load proof")
                QMessageBox.warning(self, "Proof", str(exc))
            return
        if token == self._token:
            await self._show(proof, token)

    # ── show

    async def _show(self, proof: dict[str, Any], token: int) -> None:
        reg = proof.get("register") or {}
        row = proof.get("row") or {}
        link = proof.get("link") or {}
        pays: list[dict[str, Any]] = list(proof.get("payments") or [])
        bill = proof.get("bill")
        self._register = reg
        self._payments = pays
        self._link = link
        self._day = proof.get("day") or ""
        self.download_all_btn.setEnabled(bool(pays or bill))
        self.pack_btn.setEnabled(bool(self._day))
        self.change_btn.setEnabled(bool(pays))
        self.change_btn.setToolTip("" if pays else
                                   "No payment yet — on the Proof page tick this row and a payment, then Link selected")
        day = proof.get("day") or ""
        self.crumb.setText(f"Proof · {_short_day(day)} /")
        desc = reg.get("description") or (pays[0].get("payee") if pays else "") or ""
        amount = reg.get("amount") if reg.get("amount") is not None else (pays[0].get("amount") if pays else None)
        self.title.setText(f"{sentence(desc)} · TZS {S.money(amount)}")
        st = row.get("status") if row else ("linked" if pays and pays[0].get("status") == "linked" else "none")
        if st and st != "none":
            label = row.get("status_label") if row else (pays[0].get("link_label") or "Linked")
            how = ", ".join(link.get("why") or [])[:40] if link else ""
            S.set_chip(self.status_chip, f"Linked · {label}" + (f" ({how})" if how else ""),
                       S.ROW_TONE.get(st, "green"))
        else:
            S.set_chip(self.status_chip, "No payment found" if row else "Not linked", "red")
        self.status_chip.show()
        if reg.get("verified"):
            who = reg.get("verified_by") or "—"
            S.set_chip(self.verified_chip, f"Verified by {who} · {_stamp(reg.get('verified_at'))}".rstrip(" ·"), "blue")
            self.verified_chip.show()

        self._fill_register(reg, day, proof.get("note"))
        self._fill_payment(pays)
        self._fill_why(row, link, pays, bill, proof.get("checks") or [])

        self._bill_ids = {bill["id"]} if bill else set()
        self._pay_msg_ids = {m for p in pays for m in p.get("message_ids") or []}
        first_pay_msgs = [m for p in pays for m in (p.get("message_ids") or [])[:1]]
        self._anchor = first_pay_msgs[0] if first_pay_msgs else (bill["id"] if bill else "")
        self._day_msgs = []
        self._extra_msgs = {}
        self._fill_history(reg, link, pays)
        from tahmeed.ui.async_utils import schedule_coro

        if not self._compact:
            schedule_coro(self._load_history(token, [p["ref"] for p in pays]))
        if not self._anchor:
            self._render_conversation()
            self._fill_files()
            return
        try:
            day_ctx = await proof_service.get_context(self._anchor, whole_day=True)
            if token != self._token:
                return
            self._day_msgs = list(day_ctx.get("messages") or [])
            have = {m["id"] for m in self._day_msgs}
            for mid in (self._bill_ids | self._pay_msg_ids) - have:
                ctx = await proof_service.get_context(mid, around=0)
                for m in ctx.get("messages") or []:
                    if m["id"] == mid:
                        self._extra_msgs[mid] = m
        except Exception as exc:  # noqa: BLE001
            if token == self._token:
                self._render_conversation(error=str(exc))
            return
        if token != self._token:
            return
        self._render_conversation()
        if self._compact:
            mid, self._pending_flash = self._pending_flash or self._anchor, ""
            if mid in self._bubbles:
                self._flash(mid)
            return
        self._fill_files()

    def _clear(self, lay) -> None:
        while lay.count():
            it = lay.takeAt(0)
            if it.widget() is not None:
                S.drop(it.widget())
            elif it.layout() is not None:
                self._clear(it.layout())

    def _fill_register(self, reg: dict[str, Any], day: str, note: str | None) -> None:
        self._clear_after_title(self.reg_lay)
        if not reg:
            self.reg_card.hide()
            return
        self.reg_card.show()
        item_payee = " · ".join(x for x in (reg.get("item"), reg.get("payee")) if x)
        rows = [
            ("Date", _short_day(str(reg.get("date") or day))),
            ("Description", html.escape(reg.get("description") or "")),
            ("Amount", f"<b>{S.money(reg.get('amount'))}</b>"
             + (f" {reg['currency']}" if reg.get("currency") and reg.get("currency") != "TZS" else "")),
            ("Item / Payee", html.escape(item_payee)),
        ]
        if "cashier" in reg:
            rows.append(("Cashier", html.escape(reg.get("cashier") or "")))
            rows.append(("Approved by", html.escape(reg.get("approver") or "")))
        self.reg_lay.addWidget(_kv(rows))
        if note:
            self.reg_lay.addWidget(S.label(note, size=11, color=S.MUTED, wrap=True))

    def _fill_payment(self, pays: list[dict[str, Any]]) -> None:
        self._clear_after_title(self.pay_lay)
        if not pays:
            self.pay_lay.addWidget(S.label("No payment in the chat is linked.", color=S.MUTED, wrap=True))
            return
        for i, p in enumerate(pays[:4]):
            if i:
                sep = QFrame()
                sep.setFixedHeight(1)
                sep.setStyleSheet(f"background:{S.BORDER_SOFT}; border:none;")
                self.pay_lay.addWidget(sep)
            charges = float(p.get("fee") or 0) + float(p.get("commission") or 0)
            rows = [
                ("Reference", html.escape(p.get("ref") or "")),
                ("Channel", html.escape(p.get("channel") or "")),
                ("Paid to", html.escape(p.get("payee") or "")
                 + (f" ({html.escape(p['phone'])})" if p.get("phone") else "")),
            ]
            if p.get("control_no"):
                rows.append(("Control no.", html.escape(str(p["control_no"]))))
            rows += [
                ("Amount", f"<b>{S.money(p.get('amount'))}</b>"),
                ("Charges", S.money(charges) if charges else "—"),
                ("Time", f"{_short_day(p.get('day') or '')} {p.get('time') or ''}"),
                ("Posted by", html.escape(p.get("posted_by") or "")),
            ]
            self.pay_lay.addWidget(_kv(rows))
        if len(pays) > 4:
            self.pay_lay.addWidget(S.label(f"+ {len(pays) - 4} more payments", size=11, color=S.MUTED))

    def _fill_why(self, row, link, pays, bill, checks) -> None:
        self._clear_after_title(self.why_lay)
        lines: list[str] = []
        if any(p.get("bill_link") == "reply-quote" for p in pays) and bill:
            lines.append(f"Payment replies to {bill.get('requester') or 'the bill'}’s message (web export)")
        for w in (link or {}).get("why") or (row or {}).get("why") or []:
            lines.append(str(w)[:1].upper() + str(w)[1:])
        for p in pays:
            for w in p.get("why") or []:
                t = str(w)[:1].upper() + str(w)[1:]
                if t not in lines:
                    lines.append(t)
        if link and abs(float(link.get("difference") or 0)) >= 0.5:
            reason = f" ({link['diff_reason']})" if link.get("diff_reason") else ""
            lines.append(f"Register {S.money(link.get('rows_total'))} vs paid {S.money(link.get('paid_total'))}{reason}")
        for c in checks[:4]:
            lines.append(f"Check: {c.get('detail') or c.get('label')}")
        text = "".join(f"<li>{html.escape(x)}</li>" for x in lines[:10]) or "<li>Not linked yet</li>"
        lab = S.label("", color=S.TEXT_2, wrap=True)
        lab.setTextFormat(Qt.RichText)
        lab.setText(f"<ul style='margin:0; -qt-list-indent:1; line-height:160%'>{text}</ul>")
        self.why_lay.addWidget(lab)

    @staticmethod
    def _clear_after_title(lay: QVBoxLayout) -> None:
        while lay.count() > 1:
            it = lay.takeAt(1)
            if it.widget() is not None:
                S.drop(it.widget())

    # ── conversation

    def _set_mode_pills(self, mode: str) -> None:
        for k, p in self._mode_pills.items():
            p.setChecked(k == mode)

    def _set_mode(self, mode: str) -> None:
        self._mode = mode
        self._set_mode_pills(mode)
        self._render_conversation()

    def visible_messages(self) -> list[dict[str, Any]]:
        msgs = list(self._day_msgs)
        linked = self._bill_ids | self._pay_msg_ids
        if self._mode == "linked":
            out = [m for m in msgs if m["id"] in linked] + list(self._extra_msgs.values())
            return sorted(out, key=lambda m: str(m.get("ts") or ""))
        if self._mode == "around":
            idx = next((i for i, m in enumerate(msgs) if m["id"] == self._anchor), None)
            if idx is None:
                return sorted(list(self._extra_msgs.values()), key=lambda m: str(m.get("ts") or ""))
            out = msgs[max(0, idx - 5): idx + 6]
            if self._bill_ids & set(self._extra_msgs):
                out = [self._extra_msgs[b] for b in self._bill_ids if b in self._extra_msgs] + out
            return out
        return list(self._extra_msgs.values()) + msgs

    def _render_conversation(self, error: str = "") -> None:
        body = QWidget()
        body.setStyleSheet("background:#FAFBFC;")
        lay = QVBoxLayout(body)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)
        msgs = self.visible_messages()
        self._bubbles: dict[str, QWidget] = {}
        if error:
            lay.addWidget(S.label(f"Could not load the conversation: {error}", color="#9B1C1C", wrap=True))
        elif not msgs:
            lay.addWidget(S.label("No messages for this proof.", color=S.MUTED))
        last_day = None
        for m in msgs:
            if m.get("day") != last_day:
                last_day = m.get("day")
                sep = S.label(_day_title(last_day or ""), size=11, color=S.MUTED)
                sep.setAlignment(Qt.AlignCenter)
                lay.addWidget(sep)
            w = self._bubble(m)
            self._bubbles[m["id"]] = w
            lay.addWidget(w)
        lay.addStretch()
        self.conv_area.setWidget(body)

    def _bubble(self, m: dict[str, Any]) -> QWidget:
        is_bill = m["id"] in self._bill_ids
        # compact: every confirmation is a payment (any could be the one)
        is_pay = m["id"] in self._pay_msg_ids or (self._compact and bool(m.get("payments")))
        wrap = QWidget()
        wrap.setStyleSheet("background:transparent;")
        row = QHBoxLayout(wrap)
        row.setContentsMargins(0, 0, 0, 0)
        b = QFrame()
        b.setObjectName("bubble")
        if is_pay:
            css = f"background:#EEF7F1; border:2px solid {S.GREEN};"
        elif is_bill:
            css = f"background:#fff; border:2px solid {S.PRIMARY};"
        else:
            css = f"background:#fff; border:1px solid {S.BORDER};"
        b.setStyleSheet(f"QFrame#bubble {{ {css} border-radius:10px; }}")
        b.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        bl = QVBoxLayout(b)
        bl.setContentsMargins(10, 8, 10, 8)
        bl.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(6)
        name_color = "#14632F" if is_pay else ("#0B4F86" if is_bill else _SENDER)
        top.addWidget(S.label(f"{m.get('sender') or ''} · {m.get('time') or ''}", size=11, weight=600, color=name_color))
        if is_bill:
            top.addWidget(S.chip("Bill", "blue"))
        if is_pay:
            top.addWidget(S.chip("Payment", "pay"))
        top.addStretch()
        bl.addLayout(top)
        q = m.get("quote")
        if q:
            bl.addWidget(self._quote(q))
        text = (m.get("body") or "").strip()
        if m.get("deleted"):
            text = "This message was deleted"
        parts = None if m.get("deleted") or not is_pay else confirmation_parts(m)
        if parts:
            # Several confirmations in one message: each one on its own.
            for head, part in parts:
                if head:
                    bl.addWidget(S.chip(head, "pay"), 0, Qt.AlignLeft)
                if part.strip():
                    bl.addWidget(self._text_label(part.strip(), m, is_pay))
        elif text:
            bl.addWidget(self._text_label(text, m, is_pay))
        for f in (m.get("files") or [])[:4]:
            bl.addWidget(self._file_in_bubble(f))
        if not m.get("files") and m.get("file_names"):
            bl.addWidget(S.label(" · ".join(m["file_names"][:3]) + " (not in the phone export)", size=11, color=S.MUTED, wrap=True))
        if is_pay and self._compact:
            refs = [p["ref"] for p in m.get("payments") or [] if p.get("ref")]
            if refs:
                b.setCursor(Qt.PointingHandCursor)
                b.setToolTip("Click: highlight this payment in the list")
                b.setProperty("refs", refs)
                b.installEventFilter(self)
                for lab in b.findChildren(QLabel):
                    lab.setProperty("refs", refs)
                    lab.installEventFilter(self)
        if is_pay:
            row.addStretch()
            row.addWidget(b, 0)
        else:
            row.addWidget(b, 0)
            row.addStretch()
            if not is_bill:
                eff = QGraphicsOpacityEffect(b)
                eff.setOpacity(0.7)
                b.setGraphicsEffect(eff)
        return wrap

    def _text_label(self, text: str, m: dict[str, Any], is_pay: bool) -> QLabel:
        lab = S.label("", wrap=True)
        lab.setTextFormat(Qt.RichText)
        lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lab.setText(marked_html(text, hits=search_pattern(self._query) if self._query else None,
                                bold=self._bold_values(m) if is_pay else []))
        lab.setStyleSheet(f"color:{S.TEXT}; font:12.5px {S.FONT}; background:transparent; border:none;")
        # Canvas: bubbles up to 78% of the conversation; wrap only past that.
        font = QFont("Segoe UI")
        font.setPixelSize(13)
        fm = QFontMetrics(font)
        longest = max((fm.horizontalAdvance(line) for line in text.splitlines()), default=0)
        cap, most = (300, 380) if self._compact else (440, 520)  # the pane beside a dialog is narrow
        lab.setMinimumWidth(min(longest + 6, cap))
        lab.setMaximumWidth(most)
        return lab

    def _quote(self, q: dict[str, Any]) -> QWidget:
        """The quoted message: its words and, for a reply to a file, the file."""
        box = _ClickFrame()
        box.setObjectName("quote")
        box.setStyleSheet(
            "QFrame#quote { background:#fff; border:none; border-left:3px solid #9CA3AF; }"
            "QFrame#quote:hover { background:#F3F4F6; border-left:3px solid #6B7280; }"
        )
        target = q.get("reply_to") or q.get("message_id")
        if target:
            box.setCursor(Qt.PointingHandCursor)
            box.setToolTip("Go to the message this replies to")
            box.clicked.connect(lambda mid=target: self._go_to(mid))
        ql = QVBoxLayout(box)
        ql.setContentsMargins(8, 3, 8, 3)
        ql.setSpacing(4)
        files = list(q.get("files") or [])
        names = list(q.get("file_names") or [])
        body = (q.get("body") or "").strip()
        if body in names:
            body = ""  # a document quoted by its name: the file below says it
        kind = q.get("kind") or ("File" if names else "")
        head = f"{q.get('sender') or ''}: {body}" if body else f"{q.get('sender') or ''}"
        lab = S.label(head[:300], color=S.TEXT_3, wrap=True)
        lab.setStyleSheet(f"color:{S.TEXT_3}; font:11.5px {S.FONT}; background:transparent; border:none;")
        ql.addWidget(lab)
        if files:
            row = QHBoxLayout()
            row.setSpacing(6)
            for f in files[:4]:
                is_img = str(f.get("content_type") or "").startswith("image/")
                th = Thumb(f["sha256"], "" if is_img else (f.get("name") or "")[:22], size=56)
                th.setToolTip(f"Replied to: {f.get('name') or ''}")
                th.clicked.connect(lambda _sha, ff=f: self._show_file(ff))
                if is_img and f.get("stored"):
                    from tahmeed.ui.async_utils import schedule_coro

                    schedule_coro(self._load_cover(th, f["sha256"], 56, 56))
                row.addWidget(th)
            row.addStretch()
            ql.addLayout(row)
        elif names:  # named in the chat, but not in the phone export
            ql.addWidget(S.label(f"{kind or 'File'}: {', '.join(names[:3])} (not in the phone export)",
                                 size=11, color=S.MUTED, wrap=True))
        return box

    def show_payment(self, payment: dict[str, Any], analysis: dict[str, Any] | None) -> None:
        """Compact pane: scroll to this payment's confirmation and flash it
        (the day is loaded first when it is not the one shown)."""
        mid = next(iter(payment.get("message_ids") or []), "")
        if mid and mid in getattr(self, "_bubbles", {}):
            self._flash(mid)
            return
        self._pending_flash = mid
        self.open_for(row=None, payment=payment, analysis=analysis or {})

    def _go_to(self, mid: str) -> None:
        """Scroll to message ``mid`` (the one a reply quotes) and flash it."""
        if mid in getattr(self, "_bubbles", {}):
            self._flash(mid)
            return
        if any(m["id"] == mid for m in self._day_msgs) or mid in self._extra_msgs:
            self._set_mode("day")  # it is on this day, just not shown in this mode
            self._flash(mid)
            return
        from tahmeed.ui.async_utils import schedule_coro

        schedule_coro(self._fetch_and_go(mid, self._token))

    async def _fetch_and_go(self, mid: str, token: int) -> None:
        """The quoted message is on another day: bring it in, then go there."""
        try:
            ctx = await proof_service.get_context(mid, around=0)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Replied message", f"Could not load it: {exc}")
            return
        if token != self._token:
            return
        for m in ctx.get("messages") or []:
            if m["id"] == mid:
                self._extra_msgs[mid] = m
        if mid in self._extra_msgs:
            self._set_mode("day")
            self._flash(mid)

    def _flash(self, mid: str) -> None:
        w = self._bubbles.get(mid)
        if w is None:
            return
        self.flashed = mid  # (tests)
        b = w.findChild(QFrame, "bubble")

        def show() -> None:
            try:
                self.conv_area.ensureWidgetVisible(w, 0, 80)
            except RuntimeError:  # re-rendered meanwhile
                pass

        QTimer.singleShot(0, self, show)  # after the layout has placed it
        if b is None:
            return
        css = b.styleSheet()
        b.setStyleSheet(css + " QFrame#bubble { background:#FFF4C2; border:2px solid #D97706; }")

        def back() -> None:
            try:
                b.setStyleSheet(css)
            except RuntimeError:
                pass

        QTimer.singleShot(1600, b, back)

    def _show_file(self, f: dict[str, Any]) -> None:
        """A file clicked in the conversation: shown in the Files panel (pictures open big)."""
        if self._compact or str(f.get("content_type") or "").startswith("image/"):
            open_proof_file(self, f["sha256"], f.get("name") or "")
            return
        if not any(x["sha256"] == f["sha256"] for x in self._files):
            self._files.append(f)
        self._select_file(f)

    @staticmethod
    def _bold_values(m: dict[str, Any]) -> list[str]:
        """The payment's amount and control number, bold in its confirmation."""
        out: list[str] = []
        for p in m.get("payments") or []:
            amt = p.get("amount")
            if amt is not None:
                out += [f"{float(amt):,.2f}", f"{float(amt):,.0f}"]
            if p.get("control_no"):
                out.append(str(p["control_no"]))
        return out

    # ── search in the conversation

    def eventFilter(self, obj, e) -> bool:  # noqa: N802
        if self._compact and e.type() == QEvent.MouseButtonPress and e.button() == Qt.LeftButton:
            refs = obj.property("refs") if hasattr(obj, "property") else None
            if refs:
                self.payment_clicked.emit(list(refs))  # not consumed: text stays selectable
        if obj is getattr(self, "conv_search", None) and e.type() == e.Type.KeyPress \
                and e.key() in (Qt.Key_Return, Qt.Key_Enter):
            if self._search_timer.isActive():  # typed and pressed Enter at once
                self._search_timer.stop()
                self._run_search()
            else:
                self._step_hit(-1 if e.modifiers() & Qt.ShiftModifier else 1)
            return True
        return super().eventFilter(obj, e)

    def search_hits(self, query: str) -> list[str]:
        """Ids of the day's messages holding ``query`` (spaces / commas / case ignored)."""
        want = _squash(query)
        if not want:
            return []
        seen: set[str] = set()
        msgs = sorted(list(self._extra_msgs.values()) + list(self._day_msgs), key=lambda m: str(m.get("ts") or ""))
        return [m["id"] for m in msgs
                if want in _squash(message_text(m)) and not (m["id"] in seen or seen.add(m["id"]))]

    def _run_search(self) -> None:
        self._query = self.conv_search.text().strip()
        self._hits = self.search_hits(self._query)
        self._hit_index = -1
        if self._query and self._mode != "day":
            self._mode = "day"  # the whole day is searched, so it is shown
            self._set_mode_pills("day")
        self._render_conversation()
        if self._hits:
            # start at the first hit after the linked message (else the first)
            anchor_ts = next((str(m.get("ts") or "") for m in self._day_msgs if m["id"] == self._anchor), "")
            ts = {m["id"]: str(m.get("ts") or "") for m in list(self._day_msgs) + list(self._extra_msgs.values())}
            self._hit_index = next((i for i, h in enumerate(self._hits) if ts.get(h, "") >= anchor_ts), 0) \
                if anchor_ts else 0
            self._flash(self._hits[self._hit_index])
        self._show_hit_count()

    def _step_hit(self, step: int) -> None:
        if not self._hits:
            return
        self._hit_index = (self._hit_index + step) % len(self._hits)
        self._flash(self._hits[self._hit_index])
        self._show_hit_count()

    def _show_hit_count(self) -> None:
        if not self._query:
            self.hit_count.setText("")
        elif not self._hits:
            self.hit_count.setText("No match")
        else:
            self.hit_count.setText(f"{self._hit_index + 1} of {len(self._hits)}")
        for b in (self.prev_hit, self.next_hit):
            b.setEnabled(len(self._hits) > 1)

    def _file_in_bubble(self, f: dict[str, Any]) -> QWidget:
        lab = Thumb(f["sha256"], f.get("name") or "")
        if str(f.get("content_type") or "").startswith("image/"):
            lab.setFixedSize(280, 150)
        else:
            lab.setFixedSize(280, 40)
        lab.clicked.connect(lambda _sha, ff=f: self._show_file(ff))
        if f.get("stored") and str(f.get("content_type") or "").startswith("image/"):
            from tahmeed.ui.async_utils import schedule_coro

            schedule_coro(self._load_cover(lab, f["sha256"], 280, 150))
        return lab

    async def _load_cover(self, lab: QLabel, sha: str, w: int, h: int) -> None:
        pm = _COVERS.get((sha, w, h))
        if pm is None:
            try:
                data, _ = await proof_service.get_file_bytes(sha)
            except Exception:  # noqa: BLE001
                return
            pm = cover_pixmap(data, w, h)
            if pm is not None:
                if len(_COVERS) >= _COVERS_MAX:
                    _COVERS.pop(next(iter(_COVERS)))
                _COVERS[(sha, w, h)] = pm
        try:
            if pm is not None:
                lab.setText("")
                lab.setPixmap(pm)
        except RuntimeError:  # bubble was replaced meanwhile
            pass

    # ── files

    def _fill_files(self) -> None:
        linked_ids = self._bill_ids | self._pay_msg_ids
        all_msgs = list(self._extra_msgs.values()) + self._day_msgs
        linked: dict[str, dict[str, Any]] = {}
        day: dict[str, dict[str, Any]] = {}
        for m in all_msgs:
            # the file a linked reply answers is part of the proof too
            quoted = (m.get("quote") or {}).get("files") or []
            for f in list(m.get("files") or []) + list(quoted):
                (linked if m["id"] in linked_ids else day).setdefault(f["sha256"], f)
        for sha in linked:
            day.pop(sha, None)
        stored_names = {f.get("name") for f in list(linked.values()) + list(day.values())}
        self._missing = sorted({n for m in all_msgs if m["id"] in linked_ids
                                for n in (m.get("quote") or {}).get("file_names") or []
                                if n not in stored_names})
        self._files = list(linked.values()) + list(day.values())
        self.files_count.setText(f"{len(linked)} linked · {len(linked) + len(day)} on this day")
        self._clear(self.strip)
        for i, f in enumerate(self._files[:8]):
            is_img = str(f.get("content_type") or "").startswith("image/")
            th = Thumb(f["sha256"], "" if is_img else (f.get("name") or "")[:22], active=f["sha256"] in linked)
            th.setToolTip(f.get("name") or "")
            th.clicked.connect(lambda _sha, ff=f: self._select_file(ff))
            self.strip.addWidget(th)
            if is_img and f.get("stored"):
                from tahmeed.ui.async_utils import schedule_coro

                schedule_coro(self._load_thumb(th, f))
        self.strip.addStretch()
        self._select_file(self._files[0] if self._files else None)
        if self._missing:
            names = ", ".join(self._missing[:3])
            self.sheet_note.setText(f"{names}: named in the chat, but the file was not in the uploaded "
                                    "export. Upload a phone export (with media) for this day to keep it.")
            self.sheet_note.show()
            if not self._files:
                self.preview.set_image(None, [], f"{names}\n\nnot in the uploaded export")

    async def _load_thumb(self, th: Thumb, f: dict[str, Any]) -> None:
        try:
            pm = await thumbnail(f["sha256"], f.get("content_type") or "")
        except Exception:  # noqa: BLE001
            return
        try:
            if pm is not None:
                th.setPixmap(pm)
        except RuntimeError:
            pass

    def _select_file(self, f: dict[str, Any] | None) -> None:
        self._current_file = f
        for b in (self.open_btn, self.rotate_btn, self.download_btn, self.rescan_btn):
            b.setEnabled(f is not None and bool(f.get("stored")))
        self._fill_found(f)
        self.preview_stack.setCurrentWidget(self.preview)
        self.sheet_note.hide()
        name = (f or {}).get("name") or ""
        is_img = str((f or {}).get("content_type") or "").startswith("image/")
        self.open_btn.setText("Open" if f is None or is_img else "Open in app")
        self.open_btn.setToolTip("" if f is None or is_img else "Open the whole file in its own app (Excel, Word…)")
        if f is None:
            self.preview.set_image(None, [], "No files")
            return
        if not is_img:
            self.rotate_btn.setEnabled(False)
            if is_sheet(name) and f.get("stored"):
                self.preview.set_image(None, [], "Loading…")
                from tahmeed.ui.async_utils import schedule_coro

                schedule_coro(self._load_sheet(f))
                return
            self.preview.set_image(None, [], f"{name or 'File'}\n\nOpen in app to see it")
            return
        self.preview.set_image(None, [], "Loading…")
        from tahmeed.ui.async_utils import schedule_coro

        schedule_coro(self._load_preview(f))

    async def _load_preview(self, f: dict[str, Any]) -> None:
        try:
            data, _ = await proof_service.get_file_bytes(f["sha256"])
        except Exception as exc:  # noqa: BLE001
            if self._current_file is f:
                self.preview.set_image(None, [], f"Could not load: {exc}")
            return
        if self._current_file is not f:
            return
        pm = QPixmap()
        if not pm.loadFromData(data):
            self.preview.set_image(None, [], f.get("name") or "File")
            return
        boxes = [x["box"] for x in ((f.get("scan") or {}).get("found") or [])
                 if x.get("box") and (x.get("page") in (None, 0, 1)) and self._is_payment_value(x)]
        self.preview.set_image(pm, boxes)

    async def _load_sheet(self, f: dict[str, Any]) -> None:
        import asyncio

        try:
            data, _ = await proof_service.get_file_bytes(f["sha256"])
            sheets, cut = await asyncio.to_thread(read_sheets, data, f.get("name") or "")
        except Exception as exc:  # noqa: BLE001
            if self._current_file is f:
                self.preview.set_image(None, [], f"{f.get('name') or 'File'}\n\nCould not read it here ({exc}).\n"
                                       "Open in app to see it.")
            return
        if self._current_file is not f:
            return
        self.sheet.set_sheets(sheets)
        self.preview_stack.setCurrentWidget(self.sheet)
        n = len(sheets)
        note = f"{f.get('name') or ''} · {n} sheet{'s' if n != 1 else ''}"
        if cut:
            note += " · first rows only: Open in app for all of it"
        self.sheet_note.setText(note)
        self.sheet_note.show()

    def _is_payment_value(self, found: dict[str, Any]) -> bool:
        kind, value = found.get("kind"), found.get("value")
        for p in self._payments:
            if kind == "control_no" and p.get("control_no") and str(value) == str(p["control_no"]):
                return True
            if kind == "amount" and p.get("amount") is not None:
                try:
                    if abs(float(value) - float(p["amount"])) < 0.5:
                        return True
                except (TypeError, ValueError):
                    pass
        if kind == "truck" and self._register.get("truck"):
            return str(value).replace(" ", "") == str(self._register["truck"]).replace(" ", "")
        return False

    def _fill_found(self, f: dict[str, Any] | None) -> None:
        self._clear(self.found_grid)
        scan = (f or {}).get("scan")
        if not f:
            return
        if not scan:
            self.found_grid.addWidget(S.label("Not scanned", size=12, color=S.MUTED), 0, 0)
            return
        check = f.get("scan_check") or {}
        if check.get("needs_you") and not scan.get("found"):
            self.found_grid.addWidget(S.label(check.get("note") or "Unclear — left for you", color=S.MUTED, wrap=True), 0, 0)
            return
        r = 0
        seen_kinds: set[str] = set()
        for x in scan.get("found") or []:
            kind = x.get("kind")
            if kind not in _KIND_LABEL or r >= 8:
                continue
            seen_kinds.add(kind)
            value = x.get("value")
            text = f"{_KIND_LABEL[kind]} " + (S.money(value) if kind == "amount" else str(value))
            self.found_grid.addWidget(S.label(text), r, 0)
            if self._is_payment_value(x):
                self.found_grid.addWidget(S.chip("= payment", "green"), r, 1, Qt.AlignRight)
            else:
                self.found_grid.addWidget(S.label("kept", size=11, color=S.MUTED), r, 1, Qt.AlignRight)
            r += 1
        for kind in ("control_no", "amount", "truck"):
            if kind not in seen_kinds:
                self.found_grid.addWidget(S.label(_KIND_LABEL[kind] if kind != "amount" else "Amount"), r, 0)
                self.found_grid.addWidget(S.label("none found", size=11, color=S.MUTED), r, 1, Qt.AlignRight)
                r += 1
        self.found_grid.setColumnStretch(0, 1)

    def _open_file(self) -> None:
        if self._current_file:
            open_proof_file(self, self._current_file["sha256"], self._current_file.get("name") or "")

    def _download_file(self) -> None:
        f = self._current_file
        if not f:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save file", f.get("name") or f["sha256"][:12])
        if not path:
            return
        from tahmeed.ui.async_utils import schedule_coro

        async def _save() -> None:
            try:
                data, _ = await proof_service.get_file_bytes(f["sha256"])
                with open(path, "wb") as fh:
                    fh.write(data)
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "Download", str(exc))

        schedule_coro(_save())

    def _rescan_file(self) -> None:
        f = self._current_file
        if not f:
            return
        from tahmeed.ui.async_utils import schedule_coro

        async def _go() -> None:
            try:
                await proof_service.rescan_file(f["sha256"])
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "Re-scan", str(exc))
                return
            self.rescan_btn.setText("Re-scan queued")

        schedule_coro(_go())

    # ── history

    def _fill_history(self, reg: dict[str, Any], link: dict[str, Any] | None, pays: list[dict[str, Any]],
                      events: list[dict[str, Any]] | None = None) -> None:
        """Chat payments and the automatic link, then every manual action the
        server recorded (with who and why), then the day's verify."""
        self._hist_args = (reg, link, pays)
        self._clear(self.history)
        items: list[tuple[str, str]] = []
        for p in pays[:3]:
            items.append((f"{_short_day(p.get('day') or '')[:-5]} {p.get('time') or ''}",
                          f"Paid in the chat by {p.get('posted_by') or '—'} ({p.get('ref')})"))
        if link and link.get("kind") != "manual":
            items.append(("", f"Auto-linked · {link.get('kind')} ({', '.join(link.get('why') or [])})"))
        for e in events or []:
            what = f"{e.get('action')} by {e.get('by') or '—'}"
            extra = " · ".join(x for x in (e.get("detail"), e.get("reason")) if x)
            items.append((_stamp(e.get("at")), what + (f" — {extra}" if extra else "")))
        if reg.get("verified"):
            items.append((_stamp(reg.get("verified_at")), f"Day verified by {reg.get('verified_by') or '—'}"))
        if not items:
            items.append(("", "No history yet"))
        for when, what in items:
            lab = S.label("", color=S.TEXT_2)
            lab.setTextFormat(Qt.RichText)
            lab.setText((f"<b>{html.escape(when)}</b> · " if when else "") + html.escape(what))
            lab.setWordWrap(True)
            self.history.addWidget(lab)
        self.history.addStretch()

    async def _load_history(self, token: int, refs: list[str]) -> None:
        events: dict[str, dict[str, Any]] = {}
        try:
            batches = []
            if self._tx_id:
                batches.append(await proof_service.history(transaction_id=self._tx_id))
            for ref in refs[:4]:
                batches.append(await proof_service.history(ref=ref))
        except Exception:  # noqa: BLE001 — the local history still shows
            return
        if token != self._token:
            return
        for batch in batches:
            for e in batch:
                events.setdefault(f"{e.get('at')}|{e.get('action')}|{e.get('by')}", e)
        ordered = sorted(events.values(), key=lambda e: str(e.get("at") or ""))
        self._fill_history(*self._hist_args, events=ordered)

    # ── manual actions

    def _change_link(self) -> None:
        from tahmeed.ui.accountant.proof.actions import open_link_dialog

        if not self._payments:
            return
        link = self._link or {}
        current = {"row_ids": link.get("row_ids") or ([self._tx_id] if self._tx_id else []),
                   "payment_refs": link.get("payment_refs") or [p["ref"] for p in self._payments]}
        open_link_dialog(self, self._payments, preselect=current["row_ids"], current=current)

    def _download_all(self) -> None:
        from tahmeed.ui.accountant.proof.exports import run_export

        tx, refs = self._tx_id, [p["ref"] for p in self._payments]
        if tx:
            make = lambda: proof_service.files_zip(transaction_id=tx)  # noqa: E731
        elif refs:
            make = lambda: proof_service.files_zip(ref=refs[0])  # noqa: E731
        else:
            return
        run_export(self, self.download_all_btn, make, kind="Files")

    def _pack(self) -> None:
        from datetime import date as _date

        from tahmeed.ui.accountant.proof.exports import run_export

        try:
            d = _date.fromisoformat(self._day)
        except (TypeError, ValueError):
            return
        run_export(self, self.pack_btn, lambda: proof_service.proof_pack(d, d), kind="Proof pack")

    def _on_changed(self, *_: Any) -> None:
        if self._tx_id and self.isVisible():
            self.open_transaction(self._tx_id)


__all__ = ["ContextView"]
