"""Shared transaction query helpers for the cashier/accountant APIs."""

from __future__ import annotations

import re
from datetime import date, datetime, time
from typing import Any, Sequence


REGISTER_DAY_EXPR: dict[str, Any] = {"$ifNull": ["$import_primary_date", "$date"]}

DRAFT_BASE_MATCH: dict[str, Any] = {
    "register_status": "draft",
    "verified": {"$ne": True},
    "rejected": {"$ne": True},
    "discarded": {"$ne": True},
    "deletion_requested": {"$ne": True},
    "trashed": {"$ne": True},
}

# Draft inbox day list / badge: drafts plus parked truck follow-up rows.
DRAFT_OR_PARKED_MATCH: dict[str, Any] = {
    "register_status": {"$in": ["draft", "parked"]},
    "verified": {"$ne": True},
    "rejected": {"$ne": True},
    "discarded": {"$ne": True},
    "deletion_requested": {"$ne": True},
    "trashed": {"$ne": True},
}

PARKED_BASE_MATCH: dict[str, Any] = {
    "register_status": "parked",
    "verified": {"$ne": True},
    "rejected": {"$ne": True},
    "discarded": {"$ne": True},
    "deletion_requested": {"$ne": True},
    "trashed": {"$ne": True},
}

# Open register rows for Day Issues (draft + submitted, not yet verified).
OPEN_REGISTER_MATCH: dict[str, Any] = {
    "verified": {"$ne": True},
    "rejected": {"$ne": True},
    "discarded": {"$ne": True},
    "deletion_requested": {"$ne": True},
    "trashed": {"$ne": True},
}

# Browse / Smart Search: rows that left the books (trash, pending delete,
# discarded rejects) must not appear in counts, totals or option lists.
BROWSE_VISIBLE_MATCH: dict[str, Any] = {
    "trashed": {"$ne": True},
    "deletion_requested": {"$ne": True},
    "discarded": {"$ne": True},
}


def day_bounds(target: date) -> tuple[datetime, datetime]:
    start = datetime.combine(target, time.min)
    end = datetime.combine(target, time.max).replace(microsecond=0)
    return start, end


def register_day_clause(target: date) -> dict[str, Any]:
    """Match rows that belong on this register calendar day.

    Daily-import rows are owned by ``import_primary_date`` even when their
    Excel ``date`` is earlier. Manual/legacy rows without a primary date use
    Excel ``date``.
    """
    start, end = day_bounds(target)
    return {
        "$or": [
            {"import_primary_date": {"$gte": start, "$lte": end}},
            {
                "$and": [
                    {"date": {"$gte": start, "$lte": end}},
                    {"import_primary_date": None},
                ]
            },
        ]
    }


def register_day_range_clause(
    date_from: date | None = None,
    date_to: date | None = None,
) -> dict[str, Any]:
    primary: dict[str, Any] = {}
    excel: dict[str, Any] = {}
    if date_from:
        start = datetime(date_from.year, date_from.month, date_from.day, 0, 0, 0)
        primary["$gte"] = start
        excel["$gte"] = start
    if date_to:
        end = datetime(date_to.year, date_to.month, date_to.day, 23, 59, 59)
        primary["$lte"] = end
        excel["$lte"] = end
    if not primary:
        return {}
    return {
        "$or": [
            {"import_primary_date": primary},
            {
                "$and": [
                    {"date": excel},
                    {"import_primary_date": None},
                ]
            },
        ]
    }


def filter_pending_edit_clones(docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Prefer open pending-edit clones over their master originals."""
    pending_original_ids = {
        doc.get("original_transaction_id")
        for doc in docs
        if doc.get("original_transaction_id") and not doc.get("verified")
    }
    if not pending_original_ids:
        return docs
    return [doc for doc in docs if doc.get("_id") not in pending_original_ids]


def normalize_multi_filter(value: str | Sequence[str] | None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if "," in text:
            return [part.strip() for part in text.split(",") if part.strip()]
        return [text]
    out: list[str] = []
    for item in value:
        text = str(item).strip()
        if text:
            out.append(text)
    return out


def browse_match(
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    keyword: str = "",
    truck: str = "",
    category_name: str | Sequence[str] | None = "",
    descriptions: str | Sequence[str] | None = "",
    daily_import_id: str = "",
) -> dict[str, Any]:
    """Shared match clause for browse list / distinct-option queries."""
    match: dict[str, Any] = dict(BROWSE_VISIBLE_MATCH)
    and_clauses: list[dict[str, Any]] = []

    uid = (daily_import_id or "").strip()
    if uid:
        match["daily_import_id"] = uid
    elif date_from or date_to:
        date_filter: dict[str, Any] = {}
        if date_from:
            date_filter["$gte"] = datetime(date_from.year, date_from.month, date_from.day)
        if date_to:
            date_filter["$lte"] = datetime(
                date_to.year, date_to.month, date_to.day, 23, 59, 59
            )
        match["date"] = date_filter

    cats = normalize_multi_filter(category_name)
    if cats:
        cat_ors: list[dict[str, Any]] = []
        for name in cats:
            escaped = re.escape(name)
            cat_ors.append({"category_name": {"$regex": f"^{escaped}$", "$options": "i"}})
            cat_ors.append({"item": {"$regex": f"^{escaped}$", "$options": "i"}})
        and_clauses.append({"$or": cat_ors})

    descs = normalize_multi_filter(descriptions)
    if descs:
        if isinstance(descriptions, str) and "," not in descriptions:
            clause = loose_text_clause(("description",), descs[0])
            if clause:
                and_clauses.append(clause)
        else:
            # Values picked from the Sub-Item list are real descriptions:
            # match them exactly so ticking "SEAL" does not pull in "ESEAL".
            and_clauses.append(
                {
                    "$or": [
                        {
                            "description": {
                                "$regex": f"^{re.escape(desc)}$",
                                "$options": "i",
                            }
                        }
                        for desc in descs
                    ]
                }
            )
    # The keyword box narrows further even when Sub-Items are ticked.
    kw_clause = loose_text_clause(("description", "truck_number", "memo"), keyword)
    if kw_clause:
        and_clauses.append(kw_clause)

    truck_clause = loose_text_clause(("truck_number",), truck)
    if truck_clause:
        and_clauses.append(truck_clause)

    if and_clauses:
        match["$and"] = and_clauses
    return match


# Characters people type (or leave out) inconsistently: "E-SEAL", "E SEAL",
# "ESEAL", "T 103 ABC", "T103ABC", "T.103".
_LOOSE_SEPARATORS = r"\s\-_./,:;#()"
_LOOSE_SEP_RX = f"[{_LOOSE_SEPARATORS}]*"
_LOOSE_SPLIT = re.compile(f"[{_LOOSE_SEPARATORS}]+")


def loose_text_tokens(text: str) -> list[str]:
    """Words of a search box, with spaces and punctuation dropped."""
    return [t for t in _LOOSE_SPLIT.split((text or "").strip()) if t]


def _loose_token_regex(token: str) -> str:
    # Allow optional separators between every character, so "eseal" also
    # finds "E-SEAL" / "E SEAL" and "t103" finds "T 103 ABC".
    return _LOOSE_SEP_RX.join(re.escape(ch) for ch in token)


def loose_text_clause(fields: Sequence[str], text: str) -> dict[str, Any] | None:
    """Forgiving case-insensitive "contains" search for typed text.

    - Matches anywhere in the value ("seal" finds "ESEAL", "SEAL DAR").
    - Ignores spaces / dashes / dots inside a word ("eseal" finds "E-SEAL").
    - Several words must all appear, in any order ("seal dar" finds
      "DAR E-SEAL"); with several fields each word may sit in any of them.
    Returns ``None`` for an empty box.
    """
    raw = (text or "").strip()
    if not raw:
        return None
    tokens = loose_text_tokens(raw)
    patterns = [_loose_token_regex(t) for t in tokens] or [re.escape(raw)]
    clauses: list[dict[str, Any]] = []
    for rx in patterns:
        cond = {"$regex": rx, "$options": "i"}
        if len(fields) == 1:
            clauses.append({fields[0]: cond})
        else:
            clauses.append({"$or": [{f: dict(cond)} for f in fields]})
    return clauses[0] if len(clauses) == 1 else {"$and": clauses}


def smart_search_has_filters(
    *,
    item: str = "",
    description: str = "",
    payee: str = "",
    truck: str = "",
    date_from: date | None = None,
    date_to: date | None = None,
    descriptions: Sequence[str] = (),
) -> bool:
    return bool(
        item.strip()
        or description.strip()
        or normalize_multi_filter(list(descriptions or []))
        or payee.strip()
        or truck.strip()
        or date_from
        or date_to
    )


def smart_search_match(
    *,
    item: str = "",
    description: str = "",
    payee: str = "",
    truck: str = "",
    date_from: date | None = None,
    date_to: date | None = None,
    descriptions: Sequence[str] = (),
) -> dict[str, Any]:
    """Smart Search: every filled field must match (see ``loose_text_clause``).

    ``descriptions``: picked from the list, matched exactly (any of them).

    Item checks both ``item`` and ``category_name`` because older rows only
    carry the category. Dates are inclusive and either end may be open.
    """
    match: dict[str, Any] = dict(BROWSE_VISIBLE_MATCH)
    and_clauses: list[dict[str, Any]] = []

    if date_from or date_to:
        date_filter: dict[str, Any] = {}
        if date_from:
            date_filter["$gte"] = datetime(date_from.year, date_from.month, date_from.day)
        if date_to:
            date_filter["$lte"] = datetime(
                date_to.year, date_to.month, date_to.day, 23, 59, 59
            )
        match["date"] = date_filter

    for fields, text in (
        (("item", "category_name"), item),
        (("description",), description),
        (("payee",), payee),
        (("truck_number",), truck),
    ):
        clause = loose_text_clause(fields, text)
        if clause:
            and_clauses.append(clause)

    picked = normalize_multi_filter(list(descriptions or []))
    if picked:
        and_clauses.append({"$or": [
            {"description": {"$regex": f"^\\s*{re.escape(d)}\\s*$", "$options": "i"}} for d in picked
        ]})

    if and_clauses:
        match["$and"] = and_clauses
    return match
