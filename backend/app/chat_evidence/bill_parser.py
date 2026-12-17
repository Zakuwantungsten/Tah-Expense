"""Bills (payment requests) posted in the group.

A bill is any non-confirmation message with an amount and a signal that it
asks for money: a phone number, an approval tag, a control number, "cash out",
"pls send/pay", or a truck plus a known category.

Amount rules, in order:
1. "pay <name> - Tsh X" / "Pls pay Jamil TSH X" / TOTAL / Jumla → that value
2. "@unit" or "X EACH" with a list of trucks (or numbered people) → count × unit
3. otherwise the sum of one amount per line (deduct/less lines negative)
Kwacha, USD, till/merchant, account and control-number lines are ignored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .textnorm import norm_phone, to_number, trucks_in

PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?255|0)\s?[67]\d{2}\s?\d{3}\s?\d{3}(?!\d)|(?<!\d)[67]\d{8}(?!\d)"
)
CONTROL_RE = re.compile(r"(?<!\d)99\d{10,11}(?!\d)")
APPROVAL_RE = re.compile(
    r"(?:b(?:o)?s{1,2}|boss)\.?\s*a(?:h)?med\s*ap+ro?ve?d|ap+ro?ved\s+by\s+[\w ]+|"
    r"app\s+by\s+\w+|\bapr(?:oved)?\b",
    re.I,
)
_TOTAL = re.compile(
    r"(?:total(?:\s+amount)?|jumla|pls pay \w+ tsh|grand total|(?:pls|please|plz)\s+(?:send|pay))"
    r"\s*[\.:=\-]?\s*(?:tsh|tzs)?\s*([\d,]*\d(?:\.\d+)?k|[\d,]{4,}(?:\.\d+)?)\b",
    re.I,
)
_PAY_TO = re.compile(
    r"(?:pls|please|plz)?\s*\bpay\s+[A-Za-z]+\s*[-:]?\s*(?:tsh|tzs)\.?\s*([\d,]{4,})"
    r"|\bpay\s+[A-Za-z]+\s*-\s*([\d,]{4,})",
    re.I,
)
_EACH = re.compile(r"(?:@\s*([\d,]+k?|\d+(?:\.\d+)?k)|([\d,]+k?|\d+k)\s*each)", re.I)
_AMOUNT = re.compile(
    r"(?<![\d\.,+])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{4,6}|\d+(?:\.\d+)?\s?[kK])(?![\d,])"
)
_NEGATIVE = re.compile(r"deduct|\bless\b|minus|=\s*-", re.I)
_SKIP_LINE = re.compile(
    r"kwacha|usd|\$|ksh|lipa|till|merchant|acc(?:ount)?\s*no|control|namba", re.I
)
_NUMBERED = re.compile(r"(?m)^\s*\*?\d{1,2}[\.\)\*]")
_ASKS = re.compile(r"pls (send|pay)|please (send|pay)|tuma|lipa|refund", re.I)

CATEGORIES: list[tuple[str, str]] = [
    ("FINAL MILEAGE", r"final mileage|balance final"),
    ("ADV MILEAGE", r"adv(ance)? .*mileage|top up\s*\n?\s*mileage"),
    ("MILEAGE", r"mileage"),
    ("RETURN", r"\breturn\b"),
    ("LOAN", r"\bloan\b"),
    ("BONUS", r"bonus|convoy leader"),
    ("PARKING", r"parking|\bpkg\b"),
    ("COUNCIL", r"council"),
    ("CARBON PERMIT", r"carbon"),
    ("GCLA", r"gcla"),
    ("FINE/PENALTY", r"fine|penalt|traffic|overload|police|late exit"),
    ("PASS/TRAVEL", r"pass cost|nauli|bus|ticket"),
    ("FUEL", r"petrol|diesel|fuel"),
    ("LUKU/UTILITIES", r"luku|maji|water|umeme|electric"),
    ("REPAIRS", r"fundi|repair|service|valve|tyre|tire|jeki|spare|bati|roofing"),
    ("FACILITATION", r"facilitat|document|passport"),
    ("ALLOWANCE", r"posho|allowance|hotel"),
    ("INSURANCE", r"insurance"),
    ("TOLL/ROAD", r"toll|road ?toll|c40|health fee"),
]


@dataclass
class ParsedBill:
    amount: float
    amount_rule: str  # "total" | "N x unit" | "lines"
    unit: float | None
    trucks: list[str]
    phones: list[str]
    controls: list[str]
    approved: bool
    approval_text: str
    cash_out: bool
    category: str
    bank_transfer: bool
    arithmetic_note: str | None = None
    items: list[float] = field(default_factory=list)


def category_of(text: str) -> str:
    for name, rx in CATEGORIES:
        if re.search(rx, text, re.I):
            return name
    return "OTHER"


def _to_amount(raw: str) -> float:
    s = raw.lower().replace(" ", "")
    return to_number(s[:-1]) * 1000 if s.endswith("k") else to_number(s)


def parse_bill(body: str) -> ParsedBill | None:
    """The bill in ``body``, or ``None`` when the message is not a bill."""
    if not body:
        return None
    text = CONTROL_RE.sub(" ", PHONE_RE.sub(" ", body))
    pay_to = [a or b for a, b in _PAY_TO.findall(text)]
    totals = pay_to or _TOTAL.findall(text)
    each = _EACH.search(text)
    line_amounts: list[float] = []
    for line in text.splitlines():
        if _SKIP_LINE.search(line) or (totals and _TOTAL.search(line)):
            continue
        found = _AMOUNT.findall(line)
        if found:
            value = _to_amount(found[-1])
            if value >= 1000:
                line_amounts.append(-value if _NEGATIVE.search(line) else value)
    trucks = trucks_in(body)
    unit = _to_amount(each.group(1) or each.group(2)) if each else None
    if unit and totals and abs(_to_amount(totals[-1]) - unit) < 1:
        totals = []  # "PLS SEND 85000 EACH" names the unit, not the total
    note: str | None = None
    if totals and not re.fullmatch(r"(?:\d{1,3}(?:,\d{3})*|\d+)(?:\.\d+)?k?", totals[-1].lower()):
        note = f"malformed total '{totals[-1]}'"
        totals = []
    numbered = len(_NUMBERED.findall(body))
    rule = "lines"
    if totals:
        amount, rule = _to_amount(totals[-1]), "total"
        others = [a for a in line_amounts if abs(a) not in (unit, amount)]
        if (
            unit
            and len(_EACH.findall(text)) == 1
            and len(trucks) >= 2
            and not others
            and abs(unit * len(trucks) - amount) > 1
        ):
            note = f"total {amount:,.0f} vs {len(trucks)} x {unit:,.0f}"
    elif each and unit and (len(trucks) >= 2 or numbered >= 2):
        count = max(len(trucks), numbered)
        amount, rule = unit * count, f"{count} x {unit:,.0f}"
    elif line_amounts:
        amount = sum(line_amounts)
    else:
        return None
    if amount < 1000:
        return None
    if totals and len(line_amounts) >= 3 and not each:
        items_sum = sum(line_amounts[:-1]) if abs(line_amounts[-1]) == amount else sum(line_amounts)
        if abs(items_sum - amount) > 1:
            extra = f"items sum {items_sum:,.0f} vs total {amount:,.0f}"
            note = f"{note}; {extra}" if note else extra

    phones = sorted({p for p in (norm_phone(x) for x in PHONE_RE.findall(body)) if p})
    approval = APPROVAL_RE.search(body)
    cash_out = bool(re.search(r"cash\s?(?:out|iut|oit|aut)\b|withdraw", body, re.I))  # typos seen: "CASH IUT"
    controls = CONTROL_RE.findall(body)
    cat = category_of(body)
    signal = (
        phones or approval or controls or cash_out or _ASKS.search(body)
        or (trucks and cat != "OTHER")
    )
    if not signal:
        return None
    return ParsedBill(
        amount=amount,
        amount_rule=rule,
        unit=unit,
        trucks=trucks,
        phones=phones,
        controls=controls,
        approved=bool(approval),
        approval_text=approval.group(0) if approval else "",
        cash_out=cash_out,
        category=cat,
        bank_transfer=bool(
            re.search(r"\b(crdb|nmb|nbc|equity|stanbic|absa|exim|bank)\b.*\b(acc|account)", body, re.I | re.S)
        ),
        arithmetic_note=note,
        items=line_amounts,
    )
