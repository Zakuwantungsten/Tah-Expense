"""Money in on a register sheet: deposits, refunds and deductions.

Payments out are negative amounts; a positive TZS line is money coming in
(a deposit to the float, a refund, a deduction). These lines are not proved
against the chat; they are listed apart, classified from their description
(the desk can mark each one by hand) and netted off in the sheet's total.
"""

from __future__ import annotations

import re
from typing import Any

from .manual import OVERRIDES

KINDS = {"deposit": "Deposit", "refund": "Refund", "deduct": "Deduct"}
UNKNOWN = "unknown"
# Every positive line is an add-back; deposit / refund / deduct only say more.
LABELS = {**KINDS, UNKNOWN: "Add-back"}

# Checked in order: a "DEDUCT REFUND" line is a deduction.
_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("deduct", ("DEDUCT", "DEDUCTION", "MAKATO", "KATO")),
    ("refund", ("REFUND", "RETURN", "RETURNED", "REJESHO", "REJESHWA", "MAREJESHO")),
    ("deposit", ("DEPOSIT", "TOP UP", "TOPUP", "CASH IN", "FLOAT IN", "RECEIVED", "AMANA", "WEKA")),
)


def classify(description: str) -> str:
    """Kind of a money-in line from its description (``unknown`` when unclear)."""
    text = " " + re.sub(r"[^A-Z0-9]+", " ", (description or "").upper()) + " "
    for kind, words in _WORDS:
        if any(f" {w} " in text or text.strip().startswith(w) for w in words):
            return kind
    return UNKNOWN


def line(*, id: str, day: str, sheet: str, serial: Any, truck: str, description: str,
         amount: float, approver: str = "") -> dict[str, Any]:
    return {"id": id, "day": day, "sheet": sheet, "serial": serial, "truck": truck,
            "description": description, "amount": round(float(amount), 2), "approver": approver}


async def apply_marks(db: Any, lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Kind of each line: the desk's mark when there is one, else the guess."""
    ids = [ln["id"] for ln in lines]
    marks: dict[str, dict[str, Any]] = {}
    if ids:
        async for o in db[OVERRIDES].find(
            {"active": True, "kind": "status", "target": "row", "target_id": {"$in": ids},
             "status": {"$in": list(KINDS)}}
        ).sort("created_at", 1):
            marks[o["target_id"]] = o
    out = []
    for ln in lines:
        mark = marks.get(ln["id"])
        kind = mark["status"] if mark else classify(ln["description"])
        out.append({
            **ln, "kind": kind, "kind_label": LABELS[kind], "marked": mark is not None,
            "note": (mark or {}).get("note") or "",
            "marked_by": (mark or {}).get("created_by_name") or "",
        })
    return out


def totals(lines: list[dict[str, Any]]) -> dict[str, Any]:
    by_kind = {k: 0.0 for k in LABELS}
    for ln in lines:
        by_kind[ln["kind"]] += float(ln["amount"])
    return {
        "money_in_rows": len(lines),
        "money_in_total": round(sum(float(ln["amount"]) for ln in lines), 2),
        "money_in_by_kind": {k: round(v, 2) for k, v in by_kind.items()},
        "money_in_unclassified": sum(1 for ln in lines if ln["kind"] == UNKNOWN),
    }
