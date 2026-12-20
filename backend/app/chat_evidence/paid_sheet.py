"""Paid sheets: the Excel (or pasted list) a payment, or several, paid.

A bill is often an Excel posted in the group ("PKG AND CNL 15-12-26.xlsx")
and answered by one message holding several confirmations, one per block of
the sheet. The phone export often drops the file ("<Media omitted>"), so the
desk uploads or pastes it here. A sheet is read into **blocks**: a title
("MUCUBA COUNCIL"), the phone paid, the lines (truck + amount) and the
total. Then:

1. each block is tied to the confirmation that paid it: same phone and
   amount, or the same amount alone when only one payment fits;
2. each line is tied to the register row with the same truck and amount,
   one row per line;
3. lines no row matches are raised (omitted from the register), and so are
   blocks no confirmation paid.

Layouts read: blocks of ``title / header / truck rows / TOTAL / PHONE``
(as in PKG AND CNL), or one numbered truck list with the rate in its title
(``PARKING KURASINI 7K``) and a total. Pasted text is read the same way,
one row per line (tabs from Excel, or spaces).
"""

from __future__ import annotations

import io
import re
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Any

from .textnorm import TRUCK_RE, edit1, norm_phone, squash, trucks_in

MAX_ROWS = 3000
_HEADER = re.compile(
    r"\b(TRUCK|VEHICLE|REG(?:ISTRATION)?|GARI)\b.{0,20}\b(NO|NUMBER|CODE|NAMBA)\b|^\s*(S/?NO|NO)\.?\s*$",
    re.I,
)
_TOTAL = re.compile(r"\b(TOTAL|JUMLA|GRAND)\b", re.I)
_PHONE = re.compile(r"(?<!\d)(?:\+?\s?255|0)(?:[\s-]?\d){9}(?!\d)")
_UNIT = re.compile(
    r"(?<![\d.])(\d+(?:\.\d+)?)\s*K\b|@\s*(?:TSH?S?\.?\s*)?([\d,]{3,})|([\d,]{3,})\s*(?:/=\s*)?(?:EACH|KILA)\b",
    re.I,
)
# A plate the truck pattern does not take ("T614 EN"): still a line when it
# sits in a list (its row has no other words), so it is checked, not lost.
_PLATE = re.compile(r"^(?:T|MC|K[A-Z]{2})[ -]?\d{2,4}[ -]?[A-Z]{0,3}$")
_NUMBER = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(\s*[Kk]\b)?")
_NUM_CELL = re.compile(r"^\s*(?:TSH?S?\.?\s*)?(\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\s*(?:/=)?\s*$", re.I)


class SheetError(ValueError):
    pass


@dataclass
class SheetLine:
    truck: str  # T605EDD
    label: str  # as written: "T605 EDD"
    amount: float | None  # None: the sheet gives no amount and no rate


@dataclass
class SheetBlock:
    title: str
    phone: str | None = None  # 9 national digits
    total: float | None = None  # as written on the TOTAL line
    unit: float | None = None  # rate from the title ("7K"), when lines have no amount
    lines: list[SheetLine] = field(default_factory=list)

    @property
    def lines_total(self) -> float:
        return round(sum(x.amount or 0 for x in self.lines), 2)

    @property
    def amount(self) -> float:
        """What the block asks to be paid: its written total, else its lines."""
        return float(self.total) if self.total else self.lines_total

    def to_doc(self) -> dict[str, Any]:
        d = asdict(self)
        d["lines_total"] = self.lines_total
        d["amount"] = self.amount
        return d


def block_from_doc(d: dict[str, Any]) -> SheetBlock:
    return SheetBlock(
        title=str(d.get("title") or ""),
        phone=norm_phone(str(d.get("phone") or "")) or None,
        total=float(d["total"]) if d.get("total") not in (None, "") else None,
        unit=float(d["unit"]) if d.get("unit") not in (None, "") else None,
        lines=[
            SheetLine(
                truck=(trucks_in(str(x.get("truck") or x.get("label") or ""))
                       or [re.sub(r"[\s-]", "", str(x.get("truck") or "").upper())])[0],
                label=str(x.get("label") or x.get("truck") or ""),
                amount=float(x["amount"]) if x.get("amount") not in (None, "") else None,
            )
            for x in d.get("lines") or []
            if (x.get("truck") or x.get("label"))
        ],
    )


# ───────────────────────────────────────────────────────────── reading


def _number(raw: str, k: bool = False) -> float:
    v = float(raw.replace(",", ""))
    return v * 1000 if k else v


def _cell(v: Any) -> Any:
    """A float for numbers (also "10,000" typed as text), else stripped text."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)):
        return float(v)
    text = str(v).strip()
    m = _NUM_CELL.match(text)
    if m and not _PHONE.fullmatch(text.replace(" ", "")):
        return _number(m.group(1))
    return text


def _text_row(line: str) -> list[Any]:
    """A pasted line as cells: tab-separated (copied from Excel), or the text
    with its numbers pulled out (trucks and phone numbers kept as text)."""
    if "\t" in line:
        return [_cell(c) for c in line.split("\t")]
    up = line.upper()
    rest = _PHONE.sub(" ", TRUCK_RE.sub(" ", up))
    nums = [_number(m.group(1), bool(m.group(2))) for m in _NUMBER.finditer(rest)]
    return [line.strip(), *nums]


def unit_in(text: str) -> float | None:
    for m in _UNIT.finditer(text or ""):
        k, at, each = m.groups()
        try:
            v = _number(k, True) if k else _number(at or each)
        except ValueError:
            continue
        if v >= 100:
            return v
    return None


def parse_rows(rows: list[list[Any]], default_title: str = "") -> list[SheetBlock]:
    """Blocks from table rows (cells: float for numbers, text otherwise)."""
    blocks: list[SheetBlock] = []
    cur: SheetBlock | None = None
    closed = False
    title = ""
    pending_phone: str | None = None
    last = ""  # kind of the last row: line | total | title | phone | header

    for raw in rows[:MAX_ROWS]:
        cells = [c for c in map(_cell, raw) if c != ""]
        if not cells:
            continue
        texts = [c for c in cells if isinstance(c, str)]
        nums = [c for c in cells if isinstance(c, float)]
        joined = squash(" ".join(texts))
        trucks = trucks_in(joined)
        if not trucks and cur is not None and not closed and len(texts) == 1 \
                and _PLATE.match(texts[0].upper()):
            trucks = [re.sub(r"[ -]", "", texts[0].upper())]
        if trucks and not _TOTAL.search(joined):
            if cur is None or closed:
                cur = SheetBlock(title=title or default_title or f"Block {len(blocks) + 1}",
                                 phone=pending_phone, unit=unit_in(title))
                blocks.append(cur)
                closed, pending_phone = False, None
            big = [n for n in nums if n >= 100]
            amount = big[-1] if big else None
            labels = [m.group(0).strip() for m in TRUCK_RE.finditer(joined.upper())] or [joined.upper()]
            for i, t in enumerate(trucks):
                label = next((x for x in labels if re.sub(r"[ -]", "", x) == t), t)
                share = round(amount / len(trucks), 2) if amount is not None else None
                cur.lines.append(SheetLine(truck=t, label=label, amount=share))
            last = "line"
            continue
        phones = [p for p in (norm_phone(m.group(0)) for m in _PHONE.finditer(joined)) if p]
        if _TOTAL.search(joined):
            big = [n for n in nums if n >= 100]
            if cur is not None and big:
                cur.total = big[-1]
                closed = True
            if phones and cur is not None and cur.phone is None:
                cur.phone = phones[0]
            last = "total"
            continue
        if phones:
            # After a block's TOTAL (or its last line) the phone is that
            # block's; after a title it is the next block's.
            if cur is not None and cur.phone is None and last in ("total", "line"):
                cur.phone = phones[0]
            else:
                pending_phone = phones[0]
            last = "phone"
            continue
        if _HEADER.search(joined):
            last = "header"
            continue
        if texts and (not [n for n in nums if n >= 100] or unit_in(joined)):
            if cur is not None and cur.lines:
                closed = True
            title = joined
            last = "title"
    for b in blocks:
        if b.unit is None and all(x.amount is None for x in b.lines) and b.total and b.lines:
            per = b.total / len(b.lines)
            if abs(per - round(per)) < 0.01:
                b.unit = round(per)
        if b.unit is not None:
            for x in b.lines:
                if x.amount is None:
                    x.amount = b.unit
    return [b for b in blocks if b.lines]


def parse_excel(content: bytes, name: str = "") -> list[SheetBlock]:
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 — not an Excel file
        raise SheetError(f"Could not read '{name or 'the file'}' as Excel: {exc}") from None
    blocks: list[SheetBlock] = []
    try:
        for ws in wb.worksheets[:10]:
            rows = [list(r) for _, r in zip(range(MAX_ROWS), ws.iter_rows(values_only=True))]
            blocks += parse_rows(rows, default_title=ws.title if len(wb.worksheets) > 1 else "")
    finally:
        wb.close()
    return blocks


def parse_text(text: str) -> list[SheetBlock]:
    return parse_rows([_text_row(line) for line in (text or "").splitlines() if line.strip()])


# ───────────────────────────────────────────────────────────── matching


@dataclass
class BlockResult:
    sheet_id: str
    sheet_name: str
    index: int
    block: SheetBlock
    ref: str | None = None
    why: list[str] = field(default_factory=list)
    row_ids: list[str | None] = field(default_factory=list)  # per line: the row, or None
    held: bool = False  # its payment is linked by hand: the desk's link stands

    def to_doc(self) -> dict[str, Any]:
        return {
            "sheet_id": self.sheet_id, "sheet_name": self.sheet_name, "index": self.index,
            "title": self.block.title, "phone": self.block.phone, "amount": self.block.amount,
            "total": self.block.total, "lines_total": self.block.lines_total, "ref": self.ref,
            "why": self.why,
            "lines": [{"truck": x.truck, "label": x.label, "amount": x.amount, "row_id": rid}
                      for x, rid in zip(self.block.lines, self.row_ids)],
            "missing": 0 if self.held else sum(1 for rid in self.row_ids if rid is None),
            "held": self.held,
        }


def _near(a: str, b: str, days: int) -> bool:
    try:
        return abs((date.fromisoformat(a) - date.fromisoformat(b)).days) <= days
    except ValueError:
        return False


def match_blocks(sheets: list[dict[str, Any]], payments: list[Any], allowance) -> list[BlockResult]:
    """Each block of the stored sheets with the confirmation that paid it.

    ``payments`` have ``ref``, ``amount``, ``phone``, ``acct`` and a day
    (``first.msg.day``). Best pairs first; a payment pays one block."""
    results: list[BlockResult] = []
    for s in sheets:
        for i, d in enumerate(s.get("blocks") or []):
            results.append(BlockResult(str(s["_id"]), s.get("name") or "Paid sheet", i, block_from_doc(d)))
    pairs: list[tuple[float, int, Any, list[str]]] = []
    for n, br in enumerate(results):
        s = next(x for x in sheets if str(x["_id"]) == br.sheet_id)
        hint = set(s.get("payment_refs") or [])
        lo = (date.fromisoformat(s["day_from"]) - timedelta(days=1)).isoformat()
        hi = (date.fromisoformat(s["day_to"]) + timedelta(days=2)).isoformat()
        b = br.block
        amounts = [p for p in payments if abs(p.amount - b.amount) < 1 and lo <= p.first.msg.day <= hi]
        same_phone = [p for p in payments if b.phone and b.phone in {p.phone, norm_phone(p.acct)}
                      and lo <= p.first.msg.day <= hi]
        for p in payments:
            if not (lo <= p.first.msg.day <= hi) and p.ref not in hint:
                continue
            phone = bool(b.phone) and b.phone in {p.phone, norm_phone(p.acct)}
            exact = abs(p.amount - b.amount) < 1
            fee = 0 < p.amount - b.amount <= allowance(b.amount)
            hinted = p.ref in hint
            if phone and (exact or fee):
                score, why = 10.0, ["phone", "amount" if exact else "amount + cash-out fee"]
            elif exact and (hinted or len(amounts) == 1):
                score, why = 8.0 if hinted else 6.0, ["amount"] + (["chosen"] if hinted else ["only payment of it"])
            elif phone and hinted:
                score, why = 5.0, ["phone", "chosen", "amount differs"]
            elif phone and len(same_phone) == 1:
                score, why = 3.0, ["phone", "only payment to it", "amount differs"]
            elif hinted and len(hint) == 1 and len(s.get("blocks") or []) == 1:
                score, why = 4.0, ["chosen", "amount differs"]
            else:
                continue
            pairs.append((score + (1 if hinted else 0), n, p, why))
    taken_refs: set[str] = set()
    for score, n, p, why in sorted(pairs, key=lambda t: (-t[0], t[1])):
        br = results[n]
        if br.ref is not None or p.ref in taken_refs:
            continue
        br.ref, br.why = p.ref, why
        taken_refs.add(p.ref)
    return results


def match_lines(block: SheetBlock, rows: list[Any], day: str, used: set[str]) -> list[str | None]:
    """The register row of each line: same truck and amount, near the
    payment's day, one row per line; a truck typed one letter off counts
    when the amount agrees and the row's truck is not on the sheet."""
    sheet_trucks = {x.truck for x in block.lines}
    title = set(re.findall(r"[A-Z]{4,}", block.title.upper()))
    out: list[str | None] = []
    last_serial: int | None = None
    for x in block.lines:
        def ok_amount(r: Any) -> bool:
            return x.amount is None or abs(r.amount - x.amount) < 1

        cands = [r for r in rows if r.id not in used and x.truck in r.trucks and ok_amount(r)
                 and _near(r.day, day, 2)]
        if not cands:
            cands = [r for r in rows if r.id not in used and ok_amount(r) and _near(r.day, day, 2)
                     and r.trucks and not set(r.trucks) & sheet_trucks
                     and any(len(t) >= 6 and edit1(t, x.truck) for t in r.trucks)]
            if len(cands) > 1:
                cands = []
        if not cands:
            out.append(None)
            continue

        def rank(r: Any) -> tuple:
            words = len(title & set(re.findall(r"[A-Z]{4,}", r.description.upper())))
            gap = abs((r.serial or 0) - (last_serial + 1)) if last_serial is not None and r.serial else 99
            return (-words, gap, abs((date.fromisoformat(r.day) - date.fromisoformat(day)).days))

        r = min(cands, key=rank)
        used.add(r.id)
        last_serial = r.serial
        out.append(r.id)
    return out



def link_sheets(results: list[BlockResult], rows: list[Any], payments: dict[str, Any],
                free_refs: set[str], allowance) -> list[Any]:
    """Register links for the blocks a confirmation paid: the lines' rows
    with that payment. ``free_refs``: payments no manual link holds."""
    from .register_match import RowLink

    used: set[str] = set()
    links = []
    by_id = {r.id: r for r in rows}
    for br in results:
        n = len(br.block.lines)
        if br.ref is None or br.ref not in free_refs:
            br.row_ids = [None] * n
            br.held = br.ref is not None
            continue
        p = payments[br.ref]
        br.row_ids = match_lines(br.block, rows, p.first.msg.day, used)
        rs = [by_id[rid] for rid in br.row_ids if rid is not None]
        if not rs:
            continue
        rows_total = round(sum(r.amount for r in rs), 2)
        diff = round(p.amount - rows_total, 2)
        missing = n - len(rs)
        if missing:
            reason = "partial"
        elif abs(diff) < 1:
            reason = None
        elif 0 < diff <= allowance(rows_total):
            reason = "cash-out"
        else:
            reason = "other"
        links.append(RowLink(
            "exact" if not missing and abs(diff) < 1 else "group",
            [r.id for r in rs], [p.ref], bill_id=p.bill.id if p.bill else None,
            rows_total=rows_total, paid_total=round(p.amount, 2),
            why=["paid sheet", f"{br.sheet_name} · {br.block.title}", f"{len(rs)} of {n} lines", *br.why],
            diff_reason=reason,
        ))
    return links


def _money(v: float | None) -> str:
    return "—" if v is None else f"{v:,.0f}"


def sheet_checks(results: list[BlockResult], sheets: list[dict[str, Any]], payments: dict[str, Any],
                 in_range) -> list[Any]:
    """What the desk should look at: lines not in the register, blocks no
    confirmation paid, totals that do not add up."""
    from .rules import Check

    meta = {str(s["_id"]): s for s in sheets}
    out = []
    for br in results:
        s = meta[br.sheet_id]
        b = br.block
        name = f"{br.sheet_name} · {b.title}"
        p = payments.get(br.ref or "")
        day = p.first.msg.day if p is not None else s.get("day_from")
        if not in_range(day):
            continue
        who = p.posted_by if p is not None else (s.get("created_by_name") or "")
        if p is None:
            out.append(Check("medium", "sheet_block_unpaid", day, who, b.amount,
                             f"{name}: {_money(b.amount)}" + (f" to 0{b.phone}" if b.phone else "")
                             + " — no confirmation found"))
        elif br.held:
            pass
        elif any(rid is None for rid in br.row_ids) and any(br.row_ids):
            gone = [x for x, rid in zip(b.lines, br.row_ids) if rid is None]
            listed = ", ".join(f"{x.label} {_money(x.amount)}" for x in gone[:8])
            more = f" and {len(gone) - 8} more" if len(gone) > 8 else ""
            out.append(Check("high", "sheet_line_missing", day, who,
                             round(sum(x.amount or 0 for x in gone), 2),
                             f"{len(gone)} of {len(b.lines)} lines of {name} not in the register: {listed}{more}",
                             payment_refs=[br.ref], row_ids=[r for r in br.row_ids if r]))
        elif p is not None and not any(br.row_ids) and br.row_ids:
            out.append(Check("high", "sheet_line_missing", day, who, b.lines_total,
                             f"None of the {len(b.lines)} lines of {name} is in the register",
                             payment_refs=[br.ref]))
        if b.total and abs(b.total - b.lines_total) >= 1 and all(x.amount is not None for x in b.lines):
            out.append(Check("review", "sheet_total_differs", day, who, b.total,
                             f"{name}: the lines add up to {_money(b.lines_total)}, the sheet says {_money(b.total)}",
                             payment_refs=[br.ref] if br.ref else []))
    return out
