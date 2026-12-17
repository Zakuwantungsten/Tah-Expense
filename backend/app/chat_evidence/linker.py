"""Stage A: chat bills ↔ chat payments.

Strongest evidence first (validated on 15–16 Dec: 54 of 54 reply links
found again with the replies hidden, none wrong):

1. reply quote: the cashier answered the bill with the confirmation;
2. score ≥ 6: control no. 8, phone 5, truck written above the
   confirmation 4, amount 3 (or + cash-out 2.5, or N × unit 3), wrong
   amount −2, bill already paid −6;
3. one unpaid bill in 48 h with the same amount (weak; never when the
   bill's phone differs from the wallet paid).

Pure functions over plain objects; ``analysis.py`` loads them from MongoDB.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any

from .textnorm import squash, trucks_in

QUOTE_SIMILARITY = 0.85
SCORE_ACCEPT = 6.0
_CASH_OUT_ABS = 12_000
_CASH_OUT_RATE = 0.035
_EACH_ALL = re.compile(r"(?:@\s*([\d,]+k?)|([\d,]+k?)\s*each)", re.I)
_CONFIRM_WORDS = re.compile(r"confirm payment|already paid|\bpaid\b|imelipwa|done\b", re.I)


def cash_out_allowance(amount: float) -> float:
    """Most a cash-out (withdrawal) fee adds on top of a bill."""
    return max(_CASH_OUT_ABS, amount * _CASH_OUT_RATE)


@lru_cache(maxsize=16384)
def _head90(text: str) -> str:
    return squash(text)[:90].lower()


def _ratio(a: str, b: str, floor: float = 0.0) -> float:
    """Similarity of the first 90 letters; 0 when it cannot beat ``floor``."""
    a, b = _head90(a), _head90(b)
    if not a or not b:
        return 0.0
    sm = SequenceMatcher(None, a, b)
    if sm.real_quick_ratio() < floor or sm.quick_ratio() < floor:
        return 0.0  # upper bounds: the real ratio cannot reach ``floor``
    return sm.ratio()


def _to_amount(raw: str) -> float:
    s = raw.lower().replace(",", "").strip()
    return float(s[:-1]) * 1000 if s.endswith("k") else float(s)


@dataclass
class Msg:
    id: str
    ts: datetime
    sender: str
    body: str
    quote: dict | None = None
    files: list[str] = field(default_factory=list)
    kind: str = "text"
    edited: bool = False
    day: str = ""
    local_time: str = ""
    unread: int = 0  # confirmations in it no format could read


@dataclass
class Bill:
    id: str  # message id
    msg: Msg
    amount: float
    unit: float | None
    trucks: list[str]
    phones: list[str]
    controls: list[str]
    approved: bool
    cash_out: bool
    category: str
    amount_rule: str = ""
    arithmetic_note: str | None = None
    bank_transfer: bool = False
    pays: list["Payment"] = field(default_factory=list)
    notes: list[dict] = field(default_factory=list)
    status: str = ""

    @property
    def requester(self) -> str:
        return self.msg.sender

    @property
    def text(self) -> str:
        return self.msg.body

    @property
    def units(self) -> set[float]:
        """Every ``@ unit`` / ``unit EACH`` in the bill (a bill may hold two)."""
        out = {self.unit} if self.unit else set()
        for a, b in _EACH_ALL.findall(self.text):
            try:
                out.add(_to_amount(a or b))
            except ValueError:
                continue
        return {u for u in out if u and u >= 1000}

    @property
    def paid(self) -> float:
        return sum(p.amount for p in self.pays)


@dataclass
class Posting:
    """One time a confirmation was pasted in the group."""

    msg: Msg
    trucks: list[str]


@dataclass
class Payment:
    ref: str
    amount: float
    fee: float
    commission: float
    payee: str
    phone: str | None
    acct: str
    control_no: str | None
    channel: str
    postings: list[Posting]
    selcom_seq: int | None = None
    selcom_seq_of: int | None = None
    txn_time: datetime | None = None
    text_trimmed: bool = False
    ref_missing: bool = False
    internal: bool = False
    bill: Bill | None = None
    link: str = ""  # reply-quote | auto | amount-only | ""
    why: list[str] = field(default_factory=list)
    score: float = 0.0

    @property
    def first(self) -> Posting:
        return self.postings[0]

    @property
    def ts(self) -> datetime:
        return self.first.msg.ts

    @property
    def posted_by(self) -> str:
        return self.first.msg.sender

    @property
    def trucks(self) -> list[str]:
        return self.first.trucks


def quote_bill(msg: Msg, bills: list[Bill]) -> Bill | None:
    """The bill a reply quotes (same requester, before the reply, ≤ 10 days)."""
    q = msg.quote
    if not q or not q.get("body"):
        return None
    best, best_score = None, 0.0
    for b in bills:
        if b.msg.ts > msg.ts or b.msg.ts < msg.ts - timedelta(days=10):
            continue
        if q.get("sender") and q["sender"] != b.requester:
            continue
        s = _ratio(q["body"], b.text, max(best_score, QUOTE_SIMILARITY))
        if s > best_score:
            best, best_score = b, s
    return best if best_score >= QUOTE_SIMILARITY else None


def score(p: Payment, b: Bill) -> tuple[float, list[str]]:
    s, why = 0.0, []
    if p.control_no and p.control_no in b.controls:
        s += 8
        why.append("control no.")
    if p.phone and p.phone in b.phones:
        s += 5
        why.append("phone")
    if p.trucks and set(p.trucks) & set(b.trucks):
        s += 4
        why.append("truck")
    remaining = (b.amount or 0) - b.paid
    if abs(p.amount - remaining) < 1:
        s += 3
        why.append("amount")
    elif b.cash_out and 0 < p.amount - remaining <= cash_out_allowance(remaining):
        s += 2.5
        why.append("amount + cash-out")
    elif b.unit and p.amount % b.unit == 0 and p.amount >= b.unit:
        s += 3
        why.append(f"{p.amount / b.unit:.0f} × {b.unit:,.0f}")
    elif remaining and 0.5 <= p.amount / remaining <= 1.05:
        s += 0.5
    else:
        s -= 2
    if remaining <= 0:
        s -= 6
    return s, why


def link_bills(payments: list[Payment], bills: list[Bill], *, use_quotes: bool = True) -> None:
    """Attach each payment to at most one bill (sets ``bill``, ``link``, ``why``)."""
    for b in bills:
        b.pays = []
    for p in sorted(payments, key=lambda x: x.ts):
        p.bill, p.link, p.why, p.score = None, "", [], 0.0
        if use_quotes:
            b = quote_bill(p.first.msg, bills)
            if b is not None:
                _attach(p, b, "reply-quote", ["reply"], 10.0)
                continue
        cands = [b for b in bills if p.ts - timedelta(days=4) <= b.msg.ts <= p.ts]
        scored = sorted(
            ((score(p, b), b) for b in cands), key=lambda t: (t[0][0], t[1].msg.ts), reverse=True
        )
        if scored and scored[0][0][0] >= SCORE_ACCEPT:
            (sc, why), b = scored[0]
            _attach(p, b, "auto", why, sc)
            continue
        near = [
            b
            for b in cands
            if not b.pays
            and p.ts - b.msg.ts <= timedelta(hours=48)
            and b.amount
            and not (b.phones and p.phone and p.phone not in b.phones)
            and (
                abs(p.amount - b.amount) < 1
                or (b.cash_out and 0 < p.amount - b.amount <= cash_out_allowance(b.amount))
            )
        ]
        if len(near) == 1:
            _attach(p, near[0], "amount-only", ["amount only (one bill)"], 3.0)


def _attach(p: Payment, b: Bill, link: str, why: list[str], sc: float) -> None:
    b.pays.append(p)
    p.bill, p.link, p.why, p.score = b, link, why, sc


def collect_notes(msgs: list[Msg], bills: list[Bill], payment_msg_ids: set[str]) -> None:
    """Replies that are not payments ("Confirm payment", "Already paid")."""
    for b in bills:
        b.notes = []
    for m in msgs:
        if m.id in payment_msg_ids or not m.quote:
            continue
        b = quote_bill(m, bills)
        if b is not None:
            b.notes.append(_note(m, "reply"))
    for b in bills:
        if b.pays or not b.trucks:
            continue
        for m in msgs:
            if (
                m.sender != b.requester
                and m.id not in payment_msg_ids
                and b.msg.ts < m.ts <= b.msg.ts + timedelta(days=3)
                and len(m.body) < 120
                and set(trucks_in(m.body)) & set(b.trucks)
                and _CONFIRM_WORDS.search(m.body)
            ):
                b.notes.append(_note(m, "mentions truck"))
                if len(b.notes) >= 3:
                    break


def _note(m: Msg, how: str) -> dict[str, Any]:
    return {
        "message_id": m.id,
        "ts": m.ts,
        "sender": m.sender,
        "text": squash(m.body)[:80],
        "how": how,
    }
