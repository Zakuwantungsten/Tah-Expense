"""Check a paid list against chat confirmations (the logic, no widgets).

A confirmation often pays a list: "343,000 to EXCEL PARKING" for 49 trucks
at 7,000 — sometimes split over several confirmations sent together (three
transfers at 09:35). The desk highlights them, pastes or uploads that list,
and picks what the list paid for (one or more descriptions: PARKING,
PARKING KURASIN…). Each line (truck + amount) is looked up among the
register (or report) entries dated around the payments with those
descriptions, and gets a status:

* ``this``    — the entry is already linked to this confirmation;
* ``found``   — one entry, same truck and amount, not linked: it will be;
* ``move``    — one entry, same truck and amount, linked to another
  confirmation: it moves here (the desk is warned first);
* ``choose``  — several entries could be it (two parkings of one truck), or
  the truck is only a letter off: the desk picks one, or skips the line;
* ``amount``  — the truck is there but with another amount: the desk
  decides (take it with the difference, or skip);
* ``other``   — the truck is there only under another description: the
  desk picks it by hand, or skips the line;
* ``missing`` — no entry for that truck: omitted from the register, flagged.

A line found by mistake is unticked (``set_ticked``): it is skipped, and an
entry already linked here through it is taken off.

``plan_links`` turns the choices into the unlinks (moves, keeping the rest of
each other group linked) and the one link to make: all the confirmations
together, as one group.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

SKIP = "__skip__"
_TRUCK = re.compile(r"\b(?:T|MC)\s?\d{3,4}\s?[A-Z]{2,3}\b|\bK[A-Z]{2}\s?\d{3}[A-Z]?\b", re.I)


def norm_truck(text: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


def _edit1(a: str, b: str) -> bool:
    """One letter typed, dropped or wrong."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    if len(a) > len(b):
        a, b = b, a
    return any(b[:i] + b[i + 1:] == a for i in range(len(b)))


def row_trucks(row: dict[str, Any]) -> set[str]:
    out = {norm_truck(row.get("truck"))} - {""}
    out |= {norm_truck(m) for m in _TRUCK.findall(row.get("description") or "")}
    return out


def desc_key(row: dict[str, Any]) -> str:
    """The description without truck numbers, in capitals: what a list paid for."""
    text = _TRUCK.sub(" ", str(row.get("description") or "")).upper()
    return re.sub(r"\s+", " ", re.sub(r"[^A-Z0-9&/ ]", " ", text)).strip() or "(NO DESCRIPTION)"


def description_counts(rows: list[dict[str, Any]], lines: list["ListLine"] | None = None) -> list[tuple[str, int, int]]:
    """(description, entries, list trucks with such an entry): the list's
    descriptions first, then the most common."""
    want = {norm_truck(x.truck) for x in lines or []} - {""}
    n: dict[str, int] = {}
    hit: dict[str, set[str]] = {}
    for r in rows:
        k = desc_key(r)
        n[k] = n.get(k, 0) + 1
        hit.setdefault(k, set()).update(row_trucks(r) & want)
    return sorted(((k, n[k], len(hit[k])) for k in n), key=lambda x: (-x[2], -x[1], x[0]))


def _refs(refs: Any) -> set[str]:
    return {refs} if isinstance(refs, str) else set(refs or [])


def position(row: dict[str, Any]) -> str:
    """Where the entry sits: "Register · 16 Dec sheet · S/N 91" (report: "Report Excel")."""
    def short(day: str | None) -> str:
        try:
            d = date.fromisoformat(day or "")
        except ValueError:
            return day or "?"
        return f"{d.day} {d:%b}"

    rid = str(row.get("id") or "")
    source = "Report Excel" if ":" in rid and not rid.startswith("unsaved:") else "Register"
    sheet = row.get("sheet") or row.get("day")
    parts = [source, f"{short(sheet)} sheet"]
    if row.get("serial") not in (None, ""):
        parts.append(f"S/N {row['serial']}")
    if row.get("day") and sheet and row["day"] != sheet:
        parts.append(f"dated {short(row['day'])}")
    if rid.startswith("unsaved:"):
        parts.append("not saved")
    return " · ".join(parts)


@dataclass
class ListLine:
    truck: str            # as written: "T534 EGD"
    amount: float | None  # None: no amount on the list
    block: str = ""       # the list / block title it came from


@dataclass
class LineCheck:
    line: ListLine
    status: str                       # this | found | move | choose | amount | other | missing
    options: list[dict[str, Any]] = field(default_factory=list)  # entries it could be, best first
    choice: str | None = None         # row id, SKIP, or None (not decided yet)
    why: str = ""                     # for choose: "2 entries for this truck" / "truck one letter off"
    others: set[str] = field(default_factory=set)  # options under another description
    prev: str | None = None           # the choice before it was unticked
    manual: bool = False              # chosen / unticked by the desk (kept when the descriptions change)

    @property
    def decided(self) -> bool:
        return self.status == "missing" or self.choice is not None

    @property
    def ticked(self) -> bool:
        return self.choice not in (None, SKIP) and self.chosen_row() is not None

    def chosen_row(self) -> dict[str, Any] | None:
        if self.choice in (None, SKIP):
            return None
        return next((o for o in self.options if o["id"] == self.choice), None)


def lines_from_blocks(blocks: list[dict[str, Any]]) -> list[ListLine]:
    out = []
    for b in blocks:
        for x in b.get("lines") or []:
            amt = x.get("amount")
            out.append(ListLine(x.get("label") or x.get("truck") or "", None if amt is None else float(amt),
                                b.get("title") or ""))
    return out


def link_state(row: dict[str, Any], refs: Any) -> str:
    held = set(row.get("payment_refs") or [])
    if not held:
        return "found"
    return "this" if held & _refs(refs) else "move"


def set_ticked(c: LineCheck, on: bool) -> None:
    """Untick: skip the line (keeping the entry it was found against, to tick
    back). Tick: back to that entry (an undecided line stays undecided)."""
    if c.status == "missing":
        return
    c.manual = True
    if not on and c.choice != SKIP:
        c.prev, c.choice = c.choice, SKIP
    elif on and c.choice == SKIP:
        c.choice, c.prev = (c.prev if c.prev not in (None, SKIP) else None), None


def check_lines(lines: list[ListLine], rows: list[dict[str, Any]], refs: Any, pay_day: str | None,
                kinds: set[str] | None = None) -> list[LineCheck]:
    """Each list line against the entries around the payments (see module
    doc). ``kinds``: the descriptions the list paid for (none: every one)."""
    ref = _refs(refs)
    day0 = None
    try:
        day0 = date.fromisoformat(pay_day or "")
    except ValueError:
        pass

    def gap(r: dict[str, Any]) -> int:
        try:
            return abs((date.fromisoformat(r.get("day") or "") - day0).days) if day0 else 0
        except ValueError:
            return 99

    def amount_ok(r: dict[str, Any], x: ListLine) -> bool:
        return x.amount is None or abs(float(r.get("amount") or 0) - x.amount) < 1

    trucks = {r["id"]: row_trucks(r) for r in rows}
    inside = [r for r in rows if not kinds or desc_key(r) in kinds]
    outside = [r for r in rows if kinds and desc_key(r) not in kinds]

    def best_first(found: list[dict[str, Any]], x: ListLine) -> list[dict[str, Any]]:
        # amount agrees, these payments' / not linked, nearest day, S/N.
        return sorted(found, key=lambda r: (not amount_ok(r, x), {"this": 0, "found": 1, "move": 2}[link_state(r, ref)],
                                            gap(r), r.get("sheet") or r.get("day") or "", r.get("serial") or 0))

    def look(pool: list[dict[str, Any]], t: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        exact = [r for r in pool if t and t in trucks[r["id"]]]
        close = [] if exact else [r for r in pool if len(t) >= 6
                                  and any(len(u) >= 6 and _edit1(t, u) for u in trucks[r["id"]])]
        return exact, close

    out: list[LineCheck] = []
    used: set[str] = set()
    for x in lines:
        t = norm_truck(x.truck)
        exact, close = look(inside, t)
        o_exact, o_close = look(outside, t)
        other = best_first(o_exact or o_close, x)
        opts = best_first(exact or close, x)
        if not opts:
            if other:
                kinds_seen = sorted({desc_key(r) for r in other})
                out.append(LineCheck(x, "other", other, why="only under " + ", ".join(kinds_seen[:2]),
                                     others={r["id"] for r in other}))
            else:
                out.append(LineCheck(x, "missing"))
            continue
        fits = [r for r in exact if amount_ok(r, x)]
        alt = {r["id"] for r in other}
        opts = opts + other  # the same truck under another description: last, by hand
        if close:
            out.append(LineCheck(x, "choose", opts, why="truck one letter off", others=alt))
        elif len(exact) == 1 and fits and fits[0]["id"] not in used:
            r = fits[0]
            used.add(r["id"])
            out.append(LineCheck(x, link_state(r, ref), opts, choice=r["id"], others=alt))
        elif not fits:
            out.append(LineCheck(x, "amount", opts, why="amount differs", others=alt))
        else:
            why = f"{len(exact)} entries for this truck" if len(exact) > 1 else "entry already taken by another line"
            out.append(LineCheck(x, "choose", opts, why=why, others=alt))
    return out


def keep_choices(new: list[LineCheck], old: list[LineCheck]) -> list[LineCheck]:
    """After the descriptions change: keep what the desk chose or unticked by
    hand on each line, where that entry is still an option (an automatic
    pick is redone under the new descriptions)."""
    for c, o in zip(new, old):
        if not o.manual or (c.line.truck, c.line.amount) != (o.line.truck, o.line.amount):
            continue
        c.manual = True
        ids = {r["id"] for r in c.options}
        if o.choice == SKIP:
            c.prev = o.prev if o.prev in ids else (c.choice if c.choice is not None else None)
            c.choice = SKIP if c.status != "missing" else None
        elif o.choice in ids:
            c.choice = o.choice
    return new


def chosen_status(c: LineCheck, ref: Any) -> str:
    """What happens to the line now: link / move / already / skip / missing / undecided."""
    if c.status == "missing":
        return "missing"
    if c.choice is None:
        return "undecided"
    if c.choice == SKIP:
        return "skip"
    r = c.chosen_row()
    if r is None:
        return "undecided"
    return {"this": "already", "found": "link", "move": "move"}[link_state(r, ref)]


def duplicate_choices(checks: list[LineCheck]) -> list[str]:
    seen: dict[str, int] = {}
    for c in checks:
        if c.choice not in (None, SKIP):
            seen[c.choice] = seen.get(c.choice, 0) + 1
    return [rid for rid, n in seen.items() if n > 1]


@dataclass
class LinkPlan:
    unlinks: list[dict[str, Any]]   # {link_id, row_ids, refs, keep_ids, keep_refs, emptied, rows}
    row_ids: list[str]              # the link to make: these entries...
    refs: list[str]                 # ...with these confirmations
    new_rows: list[dict[str, Any]]  # entries the list adds
    kept_rows: list[str]            # entries already linked here, not on the list (they stay)
    dropped: list[dict[str, Any]] = field(default_factory=list)  # linked here, unticked: taken off
    joined: int = 0                 # groups of these confirmations joined into one (when > 1)


def plan_links(checks: list[LineCheck], refs: Any, links: dict[str, dict[str, Any]],
               rows_by_id: dict[str, dict[str, Any]]) -> LinkPlan:
    """The moves (each other group keeps its other entries) and the link to make.

    The groups these confirmations are already in are joined, kept whole
    (less any entry unticked on the list), and the list's entries added:
    one group with every confirmation."""
    mine_refs = _refs(refs)
    chosen = [c.chosen_row() for c in checks]
    chosen_rows = [r for r in chosen if r is not None]
    chosen_ids = list(dict.fromkeys(r["id"] for r in chosen_rows))
    mine = [lid for lid, lk in links.items() if mine_refs & set(lk.get("payment_refs") or [])]
    own_rows = list(dict.fromkeys(i for lid in mine for i in links[lid].get("row_ids") or []))
    order = list(refs) if not isinstance(refs, str) else [refs]
    all_refs = list(dict.fromkeys([r for lid in mine for r in links[lid].get("payment_refs") or []] + order))
    drop = {c.prev for c in checks if c.choice == SKIP and c.prev in own_rows} - set(chosen_ids)
    unlinks = []
    for lid, lk in links.items():
        if lid in mine:
            continue
        moved = [i for i in chosen_ids if i in (lk.get("row_ids") or [])]
        if not moved:
            continue
        keep = [i for i in lk.get("row_ids") or [] if i not in moved]
        lrefs = list(lk.get("payment_refs") or [])
        unlinks.append({"link_id": lid, "row_ids": moved, "refs": lrefs,
                        "keep_ids": keep, "keep_refs": lrefs if keep else [],
                        "emptied": not keep, "rows": [rows_by_id.get(i, {"id": i}) for i in moved]})
    row_ids = [i for i in dict.fromkeys(own_rows + chosen_ids) if i not in drop]
    new_rows = [r for r in chosen_rows if r["id"] not in own_rows]
    kept = [i for i in own_rows if i not in chosen_ids and i not in drop]
    dropped = [rows_by_id.get(i, {"id": i}) for i in own_rows if i in drop]
    return LinkPlan(unlinks, row_ids, all_refs, new_rows, kept, dropped, len(mine))


__all__ = ["SKIP", "LineCheck", "LinkPlan", "ListLine", "check_lines", "chosen_status", "desc_key",
           "description_counts", "duplicate_choices", "keep_choices", "lines_from_blocks", "link_state",
           "norm_truck", "plan_links", "position", "row_trucks", "set_ticked"]
