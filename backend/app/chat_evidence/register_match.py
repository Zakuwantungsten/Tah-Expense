"""Stage B: register rows ↔ chat payments.

The register (rows entered, or a MATUMIZI report Excel) has no payment
references, so rows are tied to payments by what they share, strongest
first; a row is used once:

1. exact: the row's truck is on the payment (or its bill) and the amounts
   are equal; a truck typed one letter off ("T59 EQF" for T569EQF) is
   strong when the amount and the words agree too;
2. strong: same truck, the row equals the *bill* and the payment differs by
   a cash-out fee or a written deduction;
3. group: several rows paid with one payment: the bill's trucks × its
   units (``@ 273,240``), or rows with one description, summing to the
   payment exactly, or short by a cash-out fee / a CHARGES row;
   or consecutive register lines (the cashier types a bill's lines
   together) adding up to the bill exactly, sharing its truck or two of
   its words;
4. one row and one payment with the same amount on the same day: strong
   when the words agree (description ↔ bill / payee), weak otherwise;
5. waiting: a row that fits a bill nobody has paid yet;
6. everything else: no payment.

Payee names only break ties.
"""

from __future__ import annotations

import itertools
import re
from functools import cached_property, lru_cache
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from difflib import SequenceMatcher

from .linker import Bill, Payment, cash_out_allowance
from .textnorm import edit1, trucks_in

_CHARGES = re.compile(r"CHARGE|WITHDRAW|CASH ?OUT|MAKATO|TRANSACTION FEE|\bFEE\b", re.I)
_DEDUCTION = re.compile(r"deduct|\bless\b|minus|advance|\badv\b", re.I)
_STOP = {
    "TAHMEED", "LIMITED", "COMPANY", "PAYMENT", "AIRTEL", "MONEY", "MPESA", "HALO", "PESA",
    "WITH", "FROM", "THIS", "THAT", "DATED", "TOTAL", "PLEASE", "SEND", "APPROVED", "AHMED",
    "BOSS", "REFUND", "FLOAT",
}
_MAX_COMBOS = 4000
_MAX_RUN = 40


@dataclass
class Row:
    id: str
    day: str  # the row's own date: matched against payment days
    description: str
    truck: str
    amount: float  # positive: money paid out
    payee: str = ""
    serial: int | None = None
    category: str = ""
    approver: str = ""  # App by: who approved the entry (shown, not matched on)
    # Register state for Phase 5 (freeze on verify); not used for matching.
    verified: bool = field(default=False, compare=False, repr=False)
    proof: dict | None = field(default=None, compare=False, repr=False)
    # Reconciled (register) day: the sheet the row is on. Differs from
    # ``day`` for a back-dated row; not used for matching.
    sheet: str = field(default="", compare=False)

    @cached_property
    def trucks(self) -> list[str]:
        found = trucks_in(self.truck)
        if found:
            return found
        plain = re.sub(r"[\s-]", "", self.truck.upper())
        return [plain] if plain and plain not in {"NONE", "NA"} else []


@dataclass
class RowLink:
    kind: str  # exact | strong | group | weak | waiting
    row_ids: list[str]
    payment_refs: list[str] = field(default_factory=list)
    bill_id: str | None = None
    rows_total: float = 0.0
    paid_total: float = 0.0
    why: list[str] = field(default_factory=list)
    diff_reason: str | None = None  # cash-out | charges-row | deduction | fee | partial | other | None
    # Id of a manual link or of a frozen snapshot (else a hash of the link).
    source_id: str | None = None

    @property
    def difference(self) -> float:
        """Payment minus rows (positive: paid more than the rows)."""
        return round(self.paid_total - self.rows_total, 2) if self.payment_refs else 0.0


@lru_cache(maxsize=8192)
def _words(text: str) -> frozenset[str]:
    return frozenset(w for w in re.findall(r"[A-Z]{4,}", (text or "").upper()) if w not in _STOP)


@lru_cache(maxsize=32768)
def _overlap(a: str, b: str) -> int:
    wa, wb = _words(a), _words(b)
    hits = len(wa & wb)
    if not hits:
        # Near spellings ("MIILEAGE" / "MILEAGE", "COUNCIL" / "COUNSIL").
        hits = sum(
            1 for x in wa for y in wb
            if len(x) >= 5 and abs(len(x) - len(y)) <= 2
            and SequenceMatcher(None, x, y).ratio() >= 0.85
        )
    return hits


def _payment_trucks(p: Payment) -> set[str]:
    out = set(p.trucks)
    if p.bill is not None:
        out |= set(p.bill.trucks)
    return out


def _payment_text(p: Payment) -> str:
    parts = [p.payee]
    if p.bill is not None:
        parts.append(p.bill.text)
    parts.extend(post.msg.body[:200] for post in p.postings)
    return " ".join(parts)


def _day(p: Payment) -> str:
    return p.first.msg.day


def _near_day(a: str, b: str, days: int = 1) -> bool:
    return abs((date.fromisoformat(a) - date.fromisoformat(b)).days) <= days


def _fits(paid: float, rows_total: float) -> tuple[bool, str | None]:
    d = round(paid - rows_total, 2)
    if abs(d) < 1:
        return True, None
    if 0 < d <= cash_out_allowance(rows_total):
        return True, "cash-out"
    return False, None


def match_register(
    rows: list[Row], payments: list[Payment], bills: list[Bill]
) -> list[RowLink]:
    links: list[RowLink] = []
    used: set[str] = set()
    paid_refs: set[str] = set()
    charges_rows = [r for r in rows if not r.trucks and _CHARGES.search(r.description)]

    def free(r: Row) -> bool:
        return r.id not in used

    def take(link: RowLink, rs: list[Row], ps: list[Payment]) -> None:
        link.row_ids = [r.id for r in rs]
        link.payment_refs = [p.ref for p in ps]
        link.rows_total = round(sum(r.amount for r in rs), 2)
        link.paid_total = round(sum(p.amount for p in ps), 2)
        used.update(r.id for r in rs)
        paid_refs.update(p.ref for p in ps)
        links.append(link)

    pays = sorted(payments, key=lambda p: (-p.amount, p.ts))

    known_trucks = {t for b in bills for t in b.trucks} | {t for p in payments for t in p.trucks}
    by_desc: dict[tuple[str, str], list[Row]] = defaultdict(list)
    for r in rows:
        if r.description and not _CHARGES.search(r.description):
            by_desc[(r.day, _norm_desc(r.description))].append(r)
    ordered = sorted((r for r in rows if r.serial is not None), key=lambda r: (r.day, r.serial))

    # Every rule runs twice: first on the payment's own day only, then with
    # its day slack, so a truck paid on two days keeps each day's row.
    for same_day in (True, False):

        def near(a: str, b: str, days: int, _same: bool = same_day) -> bool:
            return _near_day(a, b, 0 if _same else days)

        # 1. exact truck + amount
        for p in pays:
            trucks = _payment_trucks(p)
            if p.ref in paid_refs or not trucks:
                continue
            cands = [
                r for r in rows
                if free(r) and set(r.trucks) & trucks and abs(r.amount - p.amount) < 1
                and near(r.day, _day(p), 2)
            ]
            if cands:
                r = max(cands, key=lambda r: (_overlap(r.description, _payment_text(p)), -abs(
                    (date.fromisoformat(r.day) - date.fromisoformat(_day(p))).days)))
                take(RowLink("exact", [], bill_id=p.bill.id if p.bill else None,
                             why=["truck", "amount"]), [r], [p])

        # 1b. a truck typed one letter off, same amount, words agree; only for a
        #     row truck the chat never names (a real truck is never "near")
        for p in pays:
            trucks = _payment_trucks(p)
            if p.ref in paid_refs or not trucks:
                continue
            text = _payment_text(p)
            cands = [
                r for r in rows
                if free(r) and r.trucks and abs(r.amount - p.amount) < 1
                and not set(r.trucks) & known_trucks
                and near(r.day, _day(p), 1) and _overlap(r.description, text)
                and any(len(rt) >= 6 and edit1(rt, t) for rt in r.trucks for t in trucks)
            ]
            if len(cands) == 1:
                r = cands[0]
                take(RowLink("strong", [], bill_id=p.bill.id if p.bill else None,
                             why=[f"truck typed {r.truck}", "amount", "words"]), [r], [p])

        # 2. same truck, row = bill, payment differs by cash-out or deduction
        for p in pays:
            if p.ref in paid_refs or p.bill is None or not p.bill.amount:
                continue
            b = p.bill
            trucks = _payment_trucks(p)
            cands = [
                r for r in rows
                if free(r) and set(r.trucks) & trucks and abs(r.amount - b.amount) < 1
                and near(r.day, _day(p), 2)
            ]
            if len(cands) != 1:
                continue
            r = cands[0]
            d = p.amount - r.amount
            if 0 < d <= cash_out_allowance(r.amount):
                reason = "cash-out"
            elif d < 0 and _DEDUCTION.search(b.text):
                reason = "deduction"
            else:
                continue
            take(RowLink("strong", [], bill_id=b.id, why=["truck", "bill amount", reason],
                         diff_reason=reason), [r], [p])

        # 3a. group by the bill's trucks and units
        for p in pays:
            if p.ref in paid_refs:
                continue
            trucks = _payment_trucks(p)
            if len(trucks) < 2:
                continue
            units = p.bill.units if p.bill is not None else set()
            cands = [
                r for r in rows
                if free(r) and set(r.trucks) & trucks and near(r.day, _day(p), 2)
            ]
            if units:
                cands = [r for r in cands if any(abs(r.amount - u) < 1 for u in units)]
            picked = _group_subset(cands, p.amount, charges_rows, used)
            if picked:
                rs, reason = picked
                take(RowLink("group", [], bill_id=p.bill.id if p.bill else None,
                             why=["bill trucks", "units" if units else "sum"], diff_reason=reason),
                     rs, [p])

        # 3b. group by description (rows with one description, same day)
        for p in pays:
            if p.ref in paid_refs:
                continue
            fits = []
            for (day, _desc), group in by_desc.items():
                rs = [r for r in group if free(r)]
                if len(rs) < 2 or not near(day, _day(p), 1):
                    continue
                picked = _group_subset(rs, p.amount, charges_rows, used, whole_only=True)
                if not picked:
                    continue
                words = _overlap(rs[0].description, _payment_text(p))
                # A gap called a cash-out fee needs something tying these rows
                # to this payment (shared words, or a bill saying cash out);
                # else two unrelated 46,000 rows "pay" a 100,000 confirmation.
                if picked[1] == "cash-out" and not words and not (p.bill and p.bill.cash_out):
                    continue
                fits.append((picked, words))
            if not fits:
                continue
            fits.sort(key=lambda t: t[1], reverse=True)
            if len(fits) > 1 and fits[0][1] == fits[1][1]:
                continue  # two descriptions fit equally: leave it to the desk
            (rs, reason), words = fits[0]
            take(RowLink("group", [], bill_id=p.bill.id if p.bill else None,
                         why=["same description", "sum"] + (["words"] if words else []),
                         diff_reason=reason), rs, [p])

        # 3c. consecutive register lines for one bill
        for p in pays:
            if p.ref in paid_refs or p.bill is None:
                continue
            b = p.bill
            bill_trucks = set(b.trucks)
            fits = []
            for i, first in enumerate(ordered):
                if not free(first) or not near(first.day, _day(p), 1):
                    continue
                run = [first]
                for r in ordered[i + 1:i + _MAX_RUN]:
                    prev = run[-1]
                    if r.day != prev.day or r.serial != prev.serial + 1 or not free(r):
                        break
                    run.append(r)
                    if any(t not in bill_trucks for x in run for t in x.trucks):
                        break
                    total = sum(x.amount for x in run)
                    # The lines must add up to the bill itself; the payment
                    # may differ from the bill only by a cash-out fee.
                    if not b.amount or total > b.amount + 1:
                        break
                    if abs(total - b.amount) >= 1:
                        continue
                    ok, reason = _fits(p.amount, b.amount)
                    if not ok:
                        continue
                    shared = bill_trucks & {t for x in run for t in x.trucks}
                    words = _overlap(" ".join(x.description for x in run), b.text)
                    if shared or words >= 2:
                        fits.append((list(run), reason, bool(shared), words))
            if not fits:
                continue
            fits.sort(key=lambda f: (f[2], f[3]), reverse=True)
            if len(fits) > 1 and (fits[0][2], fits[0][3]) == (fits[1][2], fits[1][3]):
                continue  # two runs fit equally: leave it to the desk
            rs, reason, shared, words = fits[0]
            take(RowLink("group", [], bill_id=b.id,
                         why=["lines in a row", "sum"] + (["truck"] if shared else [])
                         + (["words"] if words else []), diff_reason=reason), rs, [p])

        # 4. one row, one payment, same amount, same day (±1)
        for p in pays:
            if p.ref in paid_refs:
                continue
            trucks = _payment_trucks(p)
            cands = [
                r for r in rows
                if free(r) and abs(r.amount - p.amount) < 1 and near(r.day, _day(p), 1)
                and not (r.trucks and trucks and not set(r.trucks) & trucks)
            ]
            if not cands:
                continue
            text = _payment_text(p)
            ranked = sorted(cands, key=lambda r: _overlap(r.description + " " + r.payee, text),
                            reverse=True)
            top = _overlap(ranked[0].description + " " + ranked[0].payee, text)
            if len(ranked) > 1 and top == _overlap(ranked[1].description + " " + ranked[1].payee, text):
                continue
            rivals = [
                q for q in pays
                if q is not p and q.ref not in paid_refs and abs(q.amount - p.amount) < 1
                and _near_day(_day(q), ranked[0].day, 1)
            ]
            if not top and (rivals or not same_day):
                continue  # amount alone: only on the payment's own day, and unique
            take(RowLink("strong" if top else "weak", [],
                         bill_id=p.bill.id if p.bill else None,
                         why=["amount"] + (["words"] if top else [])), [ranked[0]], [p])

    # 3d. part of a multi-truck bill: lines whose truck and amount the bill
    #     names, short of the payment (some lines are not in the register).
    #     The gap has no reason on purpose: it is raised for the desk.
    for p in pays:
        if p.ref in paid_refs or p.bill is None or len(p.bill.trucks) < 3:
            continue
        b = p.bill
        written = set(b.units) | {
            float(n.replace(",", "")) for n in re.findall(r"\d{1,3}(?:,\d{3})+|\d{4,}", b.text)
        }
        seen: set[tuple[str, float]] = set()
        cands = []
        for r in sorted(rows, key=lambda r: (r.day, r.serial or 0)):
            if not free(r) or not _near_day(r.day, _day(p), 1) or not r.trucks:
                continue
            truck = next((t for t in r.trucks if t in b.trucks), None)
            key = (truck or "", round(r.amount, 2))
            if truck and key not in seen and any(abs(r.amount - w) < 1 for w in written):
                seen.add(key)
                cands.append(r)
        covered = {t for r in cands for t in r.trucks if t in b.trucks}
        if (
            len(cands) >= 2
            and len(covered) >= max(2, len(b.trucks) // 2)
            and sum(r.amount for r in cands) < p.amount - 1
        ):
            take(RowLink("group", [], bill_id=b.id, why=["bill trucks", "part of bill"]),
                 cands, [p])

    # 5. waiting: fits a bill that has no payment yet
    open_bills = [b for b in bills if not b.pays and b.amount]
    for r in rows:
        if not free(r):
            continue
        for b in open_bills:
            if not (set(r.trucks) & set(b.trucks)):
                continue
            if abs(r.amount - b.amount) < 1 or any(abs(r.amount - u) < 1 for u in b.units):
                links.append(RowLink("waiting", [r.id], bill_id=b.id, rows_total=r.amount,
                                     why=["bill not paid yet"]))
                used.add(r.id)
                break
    return links


def _norm_desc(text: str) -> str:
    return re.sub(r"[^A-Z]", "", (text or "").upper())


def _group_subset(
    cands: list[Row],
    target: float,
    charges_rows: list[Row],
    used: set[str],
    *,
    whole_only: bool = False,
) -> tuple[list[Row], str | None] | None:
    """Rows from ``cands`` that a payment of ``target`` paid.

    All candidates first; then (unless ``whole_only``) fewer rows of each
    amount, most rows first. A free CHARGES row equal to the gap is added.
    """
    if not cands:
        return None
    total = sum(r.amount for r in cands)
    hit = _fit_with_charges(cands, target, total, charges_rows, used)
    if hit or whole_only:
        return hit
    by_amount: dict[float, list[Row]] = defaultdict(list)
    for r in cands:
        by_amount[round(r.amount, 2)].append(r)
    amounts = sorted(by_amount)
    ranges = [range(len(by_amount[a]), -1, -1) for a in amounts]
    combos = 0
    best: tuple[list[Row], str | None] | None = None
    for counts in itertools.product(*ranges):
        combos += 1
        if combos > _MAX_COMBOS:
            break
        n = sum(counts)
        if n < 2:
            continue
        s = sum(a * c for a, c in zip(amounts, counts))
        rs = [r for a, c in zip(amounts, counts) for r in by_amount[a][:c]]
        found = _fit_with_charges(rs, target, s, charges_rows, used)
        if found and (best is None or len(found[0]) > len(best[0])):
            best = found
    return best


def _fit_with_charges(
    rs: list[Row], target: float, total: float, charges_rows: list[Row], used: set[str]
) -> tuple[list[Row], str | None] | None:
    ok, reason = _fits(target, total)
    gap = round(target - total, 2)
    if gap > 0:
        charge = next(
            (c for c in charges_rows if c.id not in used and abs(c.amount - gap) < 1), None
        )
        if charge is not None:
            return [*rs, charge], "charges-row"
    if ok:
        return list(rs), reason
    return None
