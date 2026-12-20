"""Checks for a range: what the desk should look at, most serious first.

Severities: ``high`` (money may be wrong or missing), ``medium``,
``review`` (looks odd, often fine), ``low`` (for information).
Each check names the chat payments, bills and register rows it is about,
so the Proof tab can open them. Ported from the prototype analyzer.
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from typing import Any

from .linker import Bill, Msg, Payment, cash_out_allowance
from .register_match import Row, RowLink

SEVERITY_ORDER = {"high": 0, "medium": 1, "review": 2, "low": 3}

LABELS = {
    "paid_no_row": "Paid, no register row",
    "row_no_payment": "Row, no payment",
    "amount_differs": "Amount differs",
    "confirm_unpaid": "“Confirm payment”, unpaid",
    "selcom_gap": "Selcom counter gap",
    "same_confirmation_two_bills": "Same confirmation used for 2 bills",
    "paid_other_number": "Paid to a different number",
    "bill_no_payment": "Bill, no payment",
    "claimed_paid": "Said paid, no confirmation",
    "payment_no_bill": "Payment, no bill",
    "double_payment": "Possible double payment",
    "same_person_twice": "Same person and amount twice in 48 h",
    "bank_transfer": "Bank transfer: check bank statement",
    "no_approval": "High value, no approval tag",
    "wallet_name": "Wallet owner ≠ name in bill",
    "bill_edited": "Bill edited after posting",
    "bill_arithmetic": "Bill arithmetic",
    "failed_notice": "Failed / reversed notice",
    "unread_confirmation": "Confirmation not readable",
    "trimmed_confirmation": "Confirmation cut by hand",
    "reposted": "Confirmation posted again",
    "cash_out_fee": "Cash-out fee not consistent",
    "paid_less": "Paid less (deduction written)",
    "row_amount_differs": "Row ≠ payment",
    "sheet_line_missing": "Paid sheet line not in register",
    "sheet_block_unpaid": "Paid sheet block, no confirmation",
    "sheet_total_differs": "Paid sheet total ≠ its lines",
}

# Register lines for fees, bundles and transfer charges: no payment is posted
# for them; they are weighed against the day's fees and cash-out instead.
_FEE_ROW = re.compile(r"CHARGE|BUNDLE|\bFEES?\b|MAKATO|CASH ?OUT|WITHDRAW|SELCOM TRANSFER", re.I)
# Unlinked lines with one description on one day are raised as one check.
_ROW_GROUP = 3
_PURPOSE = re.compile(r"(?im)^.*(mileage|return|loan|bonus|final).*$")
_NAME_STOP = {
    "MILEAGE", "CONGO", "RETURN", "FINAL", "APPROVED", "AHMED", "LOAN", "BONUS", "TUNDUMA",
    "MOROGORO", "MBALA", "MBEYA", "BALANCE", "TOP", "ADD", "CASH", "OUT", "TAHMEED", "DRIVER",
    "BOSS", "DAR", "PLS", "SEND", "TOTAL", "EACH",
}


@dataclass
class Check:
    severity: str
    type: str
    day: str | None
    who: str
    amount: float | None
    detail: str
    payment_refs: list[str] = field(default_factory=list)
    bill_ids: list[str] = field(default_factory=list)
    row_ids: list[str] = field(default_factory=list)
    message_ids: list[str] = field(default_factory=list)

    @property
    def id(self) -> str:
        key = "|".join(
            [self.type, *sorted(self.payment_refs), *sorted(self.bill_ids),
             *sorted(self.row_ids), *sorted(self.message_ids)]
        )
        if not (self.payment_refs or self.bill_ids or self.row_ids or self.message_ids):
            key += "|" + self.detail  # e.g. two paid-sheet blocks nobody paid
        return hashlib.sha1(key.encode()).hexdigest()[:16]

    def to_doc(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "severity": self.severity,
            "type": self.type,
            "label": LABELS.get(self.type, self.type),
            "day": self.day,
            "who": self.who,
            "amount": self.amount,
            "detail": self.detail,
            "payment_refs": self.payment_refs,
            "bill_ids": self.bill_ids,
            "row_ids": self.row_ids,
            "message_ids": self.message_ids,
        }


def _head(text: str, n: int = 70) -> str:
    return re.sub(r"\s+", " ", text or "").strip()[:n]


def bill_status(b: Bill, end: datetime) -> str:
    if b.pays:
        d = b.paid - b.amount
        if abs(d) < 1:
            return "paid"
        if b.cash_out and 0 < d <= cash_out_allowance(b.amount):
            return "paid + cash-out"
        if d < 0 and re.search(r"deduct|less|advance|adv", b.text, re.I):
            return "paid less (deduction)"
        return "paid, amount differs"
    if b.bank_transfer:
        return "bank transfer"
    notes = " ".join(n["text"] for n in b.notes)
    if re.search(r"already paid|\bpaid\b|imelipwa", notes, re.I):
        return "said paid, no confirmation"
    if re.search(r"confirm payment", notes, re.I):
        return "“confirm payment”, not paid"
    if end - b.msg.ts < timedelta(hours=2):
        return "pending"
    return "no payment"


def _day_charges(payments: list[Payment], row_links: list[RowLink], day: str) -> float:
    """Fees on the day's payments plus cash-out gaps on its register links."""
    fees = sum(p.fee for p in payments if p.first.msg.day == day)
    by_ref = {p.ref: p for p in payments}
    cash_out = sum(
        link.difference for link in row_links
        if link.diff_reason == "cash-out" and link.payment_refs
        and by_ref.get(link.payment_refs[0]) is not None
        and by_ref[link.payment_refs[0]].first.msg.day == day
    )
    return round(fees + cash_out, 2)


def run_checks(
    *,
    day_from: str,
    day_to: str,
    msgs: list[Msg],
    bills: list[Bill],
    payments: list[Payment],
    rows: list[Row] | None,
    row_links: list[RowLink],
    end: datetime,
) -> list[Check]:
    out: list[Check] = []

    def in_range(day: str | None) -> bool:
        return day is not None and day_from <= day <= day_to

    # ---- bills
    for b in bills:
        if not in_range(b.msg.day):
            continue
        b.status = bill_status(b, end)
        head = _head(b.text)
        ids = [b.id]
        refs = [p.ref for p in b.pays]
        if b.status == "bank transfer":
            out.append(Check("medium", "bank_transfer", b.msg.day, b.requester, b.amount, head,
                             bill_ids=ids))
            continue
        if b.status == "said paid, no confirmation":
            out.append(Check("high", "claimed_paid", b.msg.day, b.requester, b.amount, head,
                             bill_ids=ids))
        elif b.status == "“confirm payment”, not paid":
            out.append(Check("medium", "confirm_unpaid", b.msg.day, b.requester, b.amount, head,
                             bill_ids=ids))
        elif b.status == "no payment":
            out.append(Check("high" if b.amount >= 300_000 else "medium", "bill_no_payment",
                             b.msg.day, b.requester, b.amount, head, bill_ids=ids))
        elif b.status == "paid, amount differs":
            many_units = len(b.units) > 1
            per_unit = bool(b.unit) and b.paid >= b.unit and b.paid % b.unit == 0
            detail = (
                f"paid {b.paid / b.unit:.0f} × {b.unit:,.0f} = {b.paid:,.0f}; check the count: {head}"
                if per_unit else
                f"asked {b.amount:,.0f} ({b.amount_rule}), paid {b.paid:,.0f}: {head}"
            )
            out.append(Check("review" if many_units or per_unit else "high", "amount_differs",
                             b.msg.day, b.requester, b.paid - b.amount, detail,
                             payment_refs=refs, bill_ids=ids))
        elif b.status == "paid less (deduction)":
            out.append(Check("low", "paid_less", b.msg.day, b.requester, b.paid - b.amount, head,
                             payment_refs=refs, bill_ids=ids))
        for p in b.pays:
            if b.phones and p.phone and p.phone not in b.phones:
                same_name = _name_in(p.payee, b.text)
                out.append(Check("review" if same_name else "high", "paid_other_number", p.first.msg.day,
                                 p.posted_by, p.amount,
                                 f"bill {', '.join(b.phones)}; paid {p.acct} ({p.payee})"
                                 + (" (same name)" if same_name else ""),
                                 payment_refs=[p.ref], bill_ids=ids))
            elif p.phone and p.phone in b.phones and not _name_in(p.payee, b.text):
                if _tokens(b.text) and _tokens(p.payee):
                    out.append(Check("review", "wallet_name", p.first.msg.day, p.posted_by, p.amount,
                                     f"{head} → wallet {p.payee}", payment_refs=[p.ref],
                                     bill_ids=ids))
        if not b.approved and b.amount >= 500_000:
            out.append(Check("medium", "no_approval", b.msg.day, b.requester, b.amount, head,
                             bill_ids=ids))
        if b.msg.edited:
            out.append(Check("review", "bill_edited", b.msg.day, b.requester, b.amount,
                             f"{b.status}: {head}", bill_ids=ids))
        if b.arithmetic_note:
            out.append(Check("review", "bill_arithmetic", b.msg.day, b.requester, b.amount,
                             f"{b.arithmetic_note}: {head}", bill_ids=ids))

    # ---- payments
    row_refs = {ref for link in row_links if link.kind != "waiting" for ref in link.payment_refs}
    for p in payments:
        day = p.first.msg.day
        if not in_range(day):
            continue
        if p.bill is None:
            on_register = p.ref in row_refs
            if on_register:
                severity = "review"  # a register line backs it; only the request is missing
            elif p.control_no or p.amount < 300_000:
                severity = "medium"
            else:
                severity = "high"
            out.append(Check(severity, "payment_no_bill", day, p.posted_by, p.amount,
                             f"{p.channel} to {p.payee} {p.acct}"
                             + (" (on the register)" if on_register else ""),
                             payment_refs=[p.ref]))
        if p.text_trimmed:
            out.append(Check("review", "trimmed_confirmation", day, p.posted_by, p.amount,
                             f"{p.ref} to {p.payee}", payment_refs=[p.ref]))
        if len(p.postings) > 1:
            first = p.postings[0]
            for again in p.postings[1:]:
                a, b2 = set(first.trucks), set(again.trucks)
                if a and b2 and not a & b2:
                    out.append(Check("high", "same_confirmation_two_bills", again.msg.day,
                                     again.msg.sender, p.amount,
                                     f"{p.ref} ({p.amount:,.0f} to {p.payee}) posted for "
                                     f"{'/'.join(sorted(a))} on {first.msg.day} {first.msg.local_time} "
                                     f"and again for {'/'.join(sorted(b2))} on {again.msg.day} "
                                     f"{again.msg.local_time}",
                                     payment_refs=[p.ref],
                                     message_ids=[first.msg.id, again.msg.id]))
                else:
                    out.append(Check("low", "reposted", again.msg.day, again.msg.sender, p.amount,
                                     f"{p.ref} also posted {first.msg.day} {first.msg.local_time}",
                                     payment_refs=[p.ref], message_ids=[again.msg.id]))

    # same person + amount twice in 48 h
    by_key: dict[tuple, list[Payment]] = defaultdict(list)
    for p in payments:
        if p.phone:
            by_key[(p.phone, p.amount)].append(p)
    for ps in by_key.values():
        ps.sort(key=lambda x: x.ts)
        for a, b2 in zip(ps, ps[1:]):
            if not in_range(b2.first.msg.day):
                continue
            if b2.ts - a.ts < timedelta(days=2) and (
                a.bill is b2.bill or a.bill is None or b2.bill is None
            ):
                out.append(Check("high", "same_person_twice", b2.first.msg.day, b2.posted_by,
                                 b2.amount, f"{b2.payee} {b2.acct}: {a.ref} and {b2.ref}",
                                 payment_refs=[a.ref, b2.ref]))

    # possible double payment: same purpose, amount, truck and phone in 3 days
    paid = sorted((b for b in bills if b.pays), key=lambda b: b.msg.ts)
    for i, a in enumerate(paid):
        for b2 in paid[i + 1:]:
            if b2.msg.ts - a.msg.ts > timedelta(days=3):
                break
            if not in_range(b2.msg.day):
                continue
            pa, pb = _purpose(a.text), _purpose(b2.text)
            if (pa and pa == pb and a.amount == b2.amount and set(a.trucks) & set(b2.trucks)
                    and set(a.phones) & set(b2.phones)):
                out.append(Check("high", "double_payment", b2.msg.day, b2.requester, b2.paid,
                                 f"{'/'.join(b2.trucks)} {b2.category} paid {a.msg.day} and {b2.msg.day}",
                                 payment_refs=[p.ref for p in a.pays + b2.pays],
                                 bill_ids=[a.id, b2.id]))

    # failed notices, unreadable confirmations
    for m in msgs:
        if not in_range(m.day):
            continue
        if m.kind == "failed":
            out.append(Check("review", "failed_notice", m.day, m.sender, None, _head(m.body, 140),
                             message_ids=[m.id]))
        elif m.kind == "unparsed" or getattr(m, "unread", 0):
            out.append(Check("review", "unread_confirmation", m.day, m.sender, None,
                             _head(m.body, 120), message_ids=[m.id]))

    # cash-out fees that differ for the same amount
    fees: dict[float, list[tuple[float, Bill]]] = defaultdict(list)
    for b in bills:
        if in_range(b.msg.day) and b.pays and b.cash_out:
            d = round(b.paid - b.amount)
            if 0 < d <= cash_out_allowance(b.amount):
                fees[b.amount].append((d, b))
    for amount, lst in fees.items():
        if len({d for d, _ in lst}) > 1:
            out.append(Check("low", "cash_out_fee", lst[-1][1].msg.day,
                             ", ".join(sorted({b.pays[0].posted_by for _, b in lst})), amount,
                             f"{amount:,.0f} got fees {sorted({d for d, _ in lst})}",
                             bill_ids=[b.id for _, b in lst]))

    # Selcom counter gaps (transactions not posted in the group)
    out.extend(_selcom_gaps(payments, in_range))

    # ---- register
    if rows is not None:
        linked_rows = {rid for link in row_links if link.kind != "waiting" for rid in link.row_ids}
        linked_refs = {ref for link in row_links for ref in link.payment_refs}
        loose: dict[tuple[str, str], list[Row]] = defaultdict(list)
        for r in rows:
            if r.id in linked_rows or not in_range(r.day):
                continue
            waiting = next((lk for lk in row_links if lk.kind == "waiting" and r.id in lk.row_ids),
                           None)
            if not r.trucks and _FEE_ROW.search(r.description):
                chat_charges = _day_charges(payments, row_links, r.day)
                out.append(Check("review", "row_no_payment", r.day, r.payee or "", r.amount,
                                 f"{r.description}: charges line; chat charges that day "
                                 f"{chat_charges:,.0f}", row_ids=[r.id]))
                continue
            if waiting:
                out.append(Check("medium", "row_no_payment", r.day, r.payee or "", r.amount,
                                 f"{r.truck or '—'} {r.description} (bill not paid yet)",
                                 row_ids=[r.id], bill_ids=[waiting.bill_id] if waiting.bill_id else []))
                continue
            loose[(r.day, re.sub(r"[^A-Z]", "", r.description.upper()))].append(r)
        for (day, _desc), group in loose.items():
            if len(group) < _ROW_GROUP:
                for r in group:
                    out.append(Check("high" if r.amount >= 300_000 else "medium",
                                     "row_no_payment", r.day, r.payee or "", r.amount,
                                     f"{r.truck or '—'} {r.description}", row_ids=[r.id]))
                continue
            total = round(sum(r.amount for r in group), 2)
            out.append(Check("high" if total >= 300_000 else "medium", "row_no_payment", day, "",
                             total, f"{group[0].description}: {len(group)} lines, no payment in "
                             "the chat (paid in one sum or outside the chat?)",
                             row_ids=[r.id for r in group]))
        for p in payments:
            if p.ref in linked_refs or not in_range(p.first.msg.day):
                continue
            out.append(Check("high" if p.amount >= 300_000 else "medium", "paid_no_row",
                             p.first.msg.day, p.posted_by, p.amount,
                             f"{p.ref} to {p.payee}" + (f" ({_head(p.bill.text, 50)})" if p.bill else ""),
                             payment_refs=[p.ref], bill_ids=[p.bill.id] if p.bill else []))
        for link in row_links:
            if link.kind in {"waiting"} or not link.payment_refs:
                continue
            d = link.difference
            if abs(d) >= 1 and link.diff_reason is None:
                out.append(Check("high", "row_amount_differs", None, "", d,
                                 f"rows {link.rows_total:,.0f} vs paid {link.paid_total:,.0f}",
                                 payment_refs=link.payment_refs, row_ids=link.row_ids))

    out.sort(key=lambda c: (SEVERITY_ORDER[c.severity], c.type, c.day or ""))
    return out


def _purpose(text: str) -> str:
    m = _PURPOSE.search(text or "")
    return re.sub(r"[^A-Z ]", "", m.group(0).upper()).strip() if m else ""


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[A-Z]{3,}", (text or "").upper())) - _NAME_STOP


def _name_in(payee: str, text: str) -> bool:
    """Any word of the wallet owner's name appears (roughly) in the bill."""
    want = _tokens(text)
    got = {w for w in re.findall(r"[A-Z]{4,}", (payee or "").upper())}
    if not want or not got:
        return False
    if want & got:
        return True
    return any(SequenceMatcher(None, g, w).ratio() >= 0.85 for g in got for w in want)


def _selcom_gaps(payments: list[Payment], in_range) -> list[Check]:
    seq = sorted((p for p in payments if p.selcom_seq and p.txn_time), key=lambda p: p.txn_time)
    runs: list[list[Payment]] = []
    cur: list[Payment] = []
    for p in seq:
        if cur and p.selcom_seq < cur[-1].selcom_seq:
            runs.append(cur)
            cur = []
        cur.append(p)
    if cur:
        runs.append(cur)
    out = []
    for run in runs:
        have = {p.selcom_seq for p in run}
        missing = sorted(set(range(min(have), max(have) + 1)) - have)
        days = [p.first.msg.day for p in run if in_range(p.first.msg.day)]
        if not missing or not days:
            continue
        out.append(Check("high", "selcom_gap", days[0], "Selcom account", None,
                         f"counter {min(have)}–{max(have)}: {len(missing)} not posted "
                         f"({', '.join(map(str, missing[:20]))}{'…' if len(missing) > 20 else ''})",
                         payment_refs=[run[0].ref, run[-1].ref]))
    return out
