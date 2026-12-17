"""Unsaved Daily Register rows for Proof (table mode).

Rows typed or imported into the register but not saved yet live only in
this PC's local draft outbox (see ``register_draft_service``). Proof sends
them with the analysis request so a day can be checked against the chat
before it is saved. Each row keeps its ``client_row_id``: once saved, the
server sees the saved copy and drops the draft one.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from typing import Any

from tahmeed.services.register_draft_service import drafts_root

# Daily Register columns (``register_delegates.COL_*``), as drafts store them.
_DATE, _ITEM, _DESC, _TRUCK, _TZS, _USD, _APR = 1, 2, 3, 4, 7, 8, 11
_DATE_FORMATS = ("%d/%m/%Y", "%d %b %Y", "%d %B %Y", "%d-%m-%Y", "%Y-%m-%d")
_SHORT_FORMATS = ("%d %b", "%d %B")


def parse_day(text: str, sheet: date) -> date | None:
    """``15 Dec`` / ``15 Dec 2026`` / ``15/12/2026`` → date. A day without a
    year takes the sheet's year (the year before when that lands well after
    the sheet: a 30 Dec line on a 2 Jan sheet)."""
    raw = (text or "").strip()
    if not raw:
        return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    for fmt in _SHORT_FORMATS:
        try:
            d = datetime.strptime(f"{raw} {sheet.year}", f"{fmt} %Y").date()
        except ValueError:
            continue
        return d.replace(year=sheet.year - 1) if d > sheet + timedelta(days=31) else d
    return None


def parse_amount(text: str) -> float | None:
    """``-300,000.00`` / ``(300,000)`` / ``52800`` → float (``None`` when blank)."""
    raw = (text or "").strip().replace(",", "").replace(" ", "")
    if not raw:
        return None
    neg = raw.startswith("(") and raw.endswith(")")
    raw = raw.strip("()")
    if not re.fullmatch(r"[-+]?\d+(\.\d+)?", raw):
        return None
    value = float(raw)
    return -abs(value) if neg else value


def _entry_rows(payload: dict[str, Any], sheet: date) -> list[dict[str, Any]]:
    out = []
    for n, entry in enumerate(payload.get("new_rows") or []):
        if not isinstance(entry, dict):
            continue
        meta = entry.get("pending_meta") or {}
        if meta.get("skipped") or meta.get("parked") or entry.get("parked"):
            continue
        cells = {int(k): str(v or "") for k, v in (entry.get("cells") or {}).items() if str(k).isdigit()}
        desc = cells.get(_DESC, "").strip().upper()
        tzs = parse_amount(cells.get(_TZS, ""))
        if not desc or tzs is None or tzs == 0:
            continue  # blank, USD-only or no amount: not petty cash
        crid = str(entry.get("client_row_id") or meta.get("client_row_id") or "").strip()
        if not crid:
            continue
        day = parse_day(cells.get(_DATE, ""), sheet) or sheet
        serial = meta.get("day_order")
        out.append({
            "client_row_id": crid,
            "day": day.isoformat(),
            "sheet": sheet.isoformat(),
            "serial": int(serial) + 1 if isinstance(serial, int) else n + 1,
            "item": cells.get(_ITEM, "").strip(),
            "description": desc,
            "truck": cells.get(_TRUCK, "").strip().upper(),
            "amount": tzs,
            "approver": cells.get(_APR, "").strip().upper(),
        })
    return out


def unsaved_rows(sheet: date) -> list[dict[str, Any]]:
    """Unsaved register rows of the ``sheet`` day in this PC's drafts (every
    user's, "my" and "merged" views), one per ``client_row_id``."""
    try:
        files = sorted(drafts_root().glob(f"*_{sheet.isoformat()}_*.json"))
    except OSError:
        return []
    seen: dict[str, dict[str, Any]] = {}
    for path in files:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict) or payload.get("register_date") != sheet.isoformat():
            continue
        for row in _entry_rows(payload, sheet):
            seen.setdefault(row["client_row_id"], row)
    return sorted(seen.values(), key=lambda r: (r["serial"] or 0))


__all__ = ["parse_amount", "parse_day", "unsaved_rows"]
