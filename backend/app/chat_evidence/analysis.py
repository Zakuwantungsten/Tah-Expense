"""Analysis of a register range: links, totals and checks.

Loads the range (plus a few days around it for bills posted earlier and
payments posted late) from MongoDB, links chat bills to payments (Stage A),
register rows to payments (Stage B), and runs the checks. Nothing is
stored: the same data always gives the same answer. The desk's manual work
(Phase 5: manual links, unlinks, statuses, frozen verified rows) is laid on
top; see ``manual.py``.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from dataclasses import asdict, dataclass
from typing import Any

from pymongo import UpdateOne

from . import PARSER_VERSION, money_in
from .bill_parser import parse_bill
from .linker import Bill, Msg, Payment, Posting, cash_out_allowance, collect_notes, link_bills
from .paid_sheet import link_sheets, match_blocks, sheet_checks
from .manual import (
    Overlay,
    ProofState,
    adopt_saved_drafts,
    cache_updates,
    load_state,
    rejected,
    snapshot_usable,
)
from .payment_parsers import extract_payments, missed_confirmations
from .register_match import Row, RowLink, match_register
from ..transaction_ops import register_day_range_clause
from .rules import LABELS, SEVERITY_ORDER, run_checks
from .textnorm import EAT

BILL_LOOKBACK_DAYS = 4
PAYMENT_SLACK_DAYS = 1

ROW_STATUS = {
    "exact": "Exact",
    "strong": "Strong",
    "group": "Group",
    "weak": "Weak",
    "waiting": "Waiting",
    "none": "No payment",
    "manual": "Manual",
    "outside": "Outside",
}
FROZEN_KINDS = {"exact", "strong", "group", "weak", "manual"}


def _days(start: date, end: date) -> list[str]:
    out, d = [], start
    while d <= end:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _msg(doc: dict[str, Any]) -> Msg:
    return Msg(
        id=str(doc["_id"]),
        ts=_aware(doc["ts"]),
        sender=doc.get("sender") or "",
        body=doc.get("body") or "",
        quote=doc.get("quote"),
        files=list(doc.get("files") or []),
        kind=doc.get("kind") or "text",
        edited=bool(doc.get("edited")),
        day=doc.get("day") or "",
        local_time=doc.get("local_time") or "",
        unread=int(doc.get("unread_confirmations") or 0),
    )


async def load_chat(db: Any, start: date, end: date) -> tuple[list[Msg], list[Bill], list[Payment]]:
    lo = start - timedelta(days=BILL_LOOKBACK_DAYS)
    hi = end + timedelta(days=PAYMENT_SLACK_DAYS)
    msgs: dict[str, Msg] = {}
    stale: dict[str, Any] = {}  # payment messages read by an older parser: id -> _id
    async for doc in db.chat_messages.find({"day": {"$in": _days(lo, hi)}}):
        msgs[str(doc["_id"])] = _msg(doc)
        if (doc.get("kind") in ("payment", "unparsed")
                and (doc.get("parser_version") or 0) < PARSER_VERSION):
            stale[str(doc["_id"])] = doc["_id"]

    bills: list[Bill] = []
    refreshed: list[UpdateOne] = []
    async for b in db.chat_bills.find({"day": {"$in": _days(lo, end)}}):
        m = msgs.get(str(b["message_id"]))
        if m is None:
            continue
        if (b.get("parser_version") or 0) < PARSER_VERSION:
            fresh = parse_bill(m.body)
            if fresh is not None:
                fields = {**asdict(fresh), "parser_version": PARSER_VERSION}
                b = {**b, **fields}
                refreshed.append(UpdateOne({"_id": b["_id"]}, {"$set": fields}))
        bills.append(
            Bill(
                id=m.id,
                msg=m,
                amount=float(b.get("amount") or 0),
                unit=b.get("unit"),
                trucks=list(b.get("trucks") or []),
                phones=list(b.get("phones") or []),
                controls=list(b.get("controls") or []),
                approved=bool(b.get("approved")),
                cash_out=bool(b.get("cash_out")),
                category=b.get("category") or "OTHER",
                amount_rule=b.get("amount_rule") or "",
                arithmetic_note=b.get("arithmetic_note"),
                bank_transfer=bool(b.get("bank_transfer")),
            )
        )
    if refreshed:
        await db.chat_bills.bulk_write(refreshed, ordered=False)
    bills.sort(key=lambda b: b.msg.ts)

    window = {mid for mid, m in msgs.items()
              if (start - timedelta(days=PAYMENT_SLACK_DAYS)).isoformat() <= m.day <= hi.isoformat()}
    from bson import ObjectId

    await _reread_payments(db, [m for mid, m in msgs.items() if mid in window], stale)

    oids = [ObjectId(x) if ObjectId.is_valid(x) else x for x in window]
    pay_docs = [d async for d in db.chat_payments.find({"message_ids": {"$in": oids}})]
    missing = {str(mid) for d in pay_docs for mid in d.get("message_ids") or []} - set(msgs)
    if missing:
        async for doc in db.chat_messages.find(
            {"_id": {"$in": [ObjectId(x) if ObjectId.is_valid(x) else x for x in missing]}}
        ):
            msgs[str(doc["_id"])] = _msg(doc)
    payments: list[Payment] = []
    for d in pay_docs:
        postings = []
        for mid in d.get("message_ids") or []:
            m = msgs.get(str(mid))
            if m is None:
                continue
            trucks = next(
                (p.trucks_in_message for p in extract_payments(m.body) if p.ref == d["ref"]),
                list(d.get("trucks_in_message") or []),
            )
            postings.append(Posting(m, trucks))
        if not postings:
            continue
        postings.sort(key=lambda x: x.msg.ts)
        txn = d.get("txn_time")
        payments.append(
            Payment(
                ref=d["ref"],
                amount=float(d.get("amount") or 0),
                fee=float(d.get("fee") or 0),
                commission=float(d.get("commission") or 0),
                payee=d.get("payee") or "",
                phone=d.get("phone"),
                acct=d.get("acct") or "",
                control_no=d.get("control_no"),
                channel=d.get("channel") or "",
                postings=postings,
                selcom_seq=d.get("selcom_seq"),
                selcom_seq_of=d.get("selcom_seq_of"),
                txn_time=_aware(txn) if txn else None,
                text_trimmed=bool(d.get("text_trimmed")),
                ref_missing=bool(d.get("ref_missing")),
            )
        )
    payments.sort(key=lambda p: p.ts)
    return sorted(msgs.values(), key=lambda m: m.ts), bills, payments


async def _reread_payments(db: Any, msgs: list[Msg], stale: dict[str, Any]) -> None:
    """Read payment messages of an older parser again: confirmations it
    missed (cut by hand, several in one message) are added; nothing is
    removed or changed."""
    from .store import payment_doc

    todo = [m for m in msgs if m.id in stale]
    if not todo:
        return
    now = datetime.now(timezone.utc)
    pay_ops: list[UpdateOne] = []
    msg_ops: list[UpdateOne] = []
    for m in todo:
        found = extract_payments(m.body)
        missed = missed_confirmations(m.body, found)
        for p in found:
            row = payment_doc(p, day=m.day, posted_at=m.ts, posted_by=m.sender,
                              message_id=stale[m.id], in_range=True, now=now)
            pay_ops.append(UpdateOne({"ref": p.ref}, {"$setOnInsert": row,
                                                      "$addToSet": {"message_ids": stale[m.id]}},
                                     upsert=True))
        kind = "payment" if found else m.kind
        msg_ops.append(UpdateOne({"_id": stale[m.id]}, {"$set": {
            "kind": kind, "unread_confirmations": missed, "parser_version": PARSER_VERSION}}))
        m.kind, m.unread = kind, missed
    if pay_ops:
        await db.chat_payments.bulk_write(pay_ops, ordered=False)
    await db.chat_messages.bulk_write(msg_ops, ordered=False)


PAID_SHEETS = "chat_paid_sheets"


async def load_paid_sheets(db: Any, range_from: str, range_to: str) -> list[dict[str, Any]]:
    """Paid sheets kept for days near the range (not removed)."""
    lo = (date.fromisoformat(range_from) - timedelta(days=2)).isoformat()
    hi = (date.fromisoformat(range_to) + timedelta(days=2)).isoformat()
    return [d async for d in db[PAID_SHEETS].find(
        {"deleted_at": None, "day_from": {"$lte": hi}, "day_to": {"$gte": lo}}).sort("created_at", 1)]


def _iso_day(value: Any) -> str:
    return (value.date() if isinstance(value, datetime) else value).isoformat()


def register_day(tx: dict[str, Any]) -> str:
    """The register day a row is on: the sheet it was imported with
    (``import_primary_date``), else its own ``date``. A back-dated line on
    the 15th's sheet belongs to the 15th, as in the daily register."""
    return _iso_day(tx.get("import_primary_date") or tx["date"])


async def load_register_rows(db: Any, start: date, end: date) -> list[Row]:
    return (await load_register(db, start, end))[0]


async def load_register(db: Any, start: date, end: date) -> tuple[list[Row], list[dict[str, Any]]]:
    """Payments out (rows) and money-in lines of the reconciled days."""
    rows: list[Row] = []
    money: list[dict[str, Any]] = []
    query = {
        **register_day_range_clause(start, end),
        "trashed": {"$ne": True},
        "discarded": {"$ne": True},
        "rejected": {"$ne": True},
    }
    found = [t async for t in db.transactions.find(query) if isinstance(t.get("date"), datetime)]
    found.sort(key=lambda t: (register_day(t), t.get("day_order") or 0, t["date"]))
    for t in found:
        amount = float(t.get("amount") or 0)
        if (t.get("currency") or "TZS") != "TZS" or amount == 0:
            continue  # USD: not petty cash
        if amount > 0:  # money in: deposit, refund, deduction
            money.append(money_in.line(
                id=str(t["_id"]), day=_iso_day(t["date"]), sheet=register_day(t),
                serial=t.get("day_order"), truck=(t.get("truck_number") or "").strip().upper(),
                description=(t.get("description") or "").strip().upper(), amount=amount,
                approver=(t.get("approver") or "").strip().upper(),
            ))
            continue
        rows.append(
            Row(
                id=str(t["_id"]),
                day=_iso_day(t["date"]),
                sheet=register_day(t),
                description=(t.get("description") or "").strip().upper(),
                truck=(t.get("truck_number") or "").strip().upper(),
                amount=-amount,
                payee=t.get("payee") or "",
                serial=t.get("day_order"),
                category=t.get("category_name") or "",
                approver=(t.get("approver") or "").strip().upper(),
                verified=bool(t.get("verified")),
                proof=t.get("proof") if isinstance(t.get("proof"), dict) else None,
            )
        )
    return rows, money


UNSAVED_PREFIX = "unsaved:"


async def unsaved_lines(
    db: Any, unsaved: list[dict[str, Any]], sheet_from: str, sheet_to: str
) -> tuple[list[Row], list[dict[str, Any]]]:
    """Register rows not saved yet (the desk PC's draft), as rows and money-in
    lines. A row already saved (same ``client_row_id``) is left to its saved copy."""
    crids = [str(u.get("client_row_id") or "") for u in unsaved]
    saved = {d["client_row_id"] async for d in db.transactions.find(
        {"client_row_id": {"$in": [c for c in crids if c]}}, {"client_row_id": 1})}
    rows: list[Row] = []
    money: list[dict[str, Any]] = []
    for u in unsaved:
        crid = str(u.get("client_row_id") or "")
        sheet = str(u.get("sheet") or sheet_from)
        amount = float(u.get("amount") or 0)
        if not crid or crid in saved or amount == 0 or not sheet_from <= sheet <= sheet_to:
            continue
        rid = UNSAVED_PREFIX + crid
        desc = str(u.get("description") or "").strip().upper()
        truck = str(u.get("truck") or "").strip().upper()
        day = str(u.get("day") or sheet)
        if amount > 0:
            money.append(money_in.line(id=rid, day=day, sheet=sheet, serial=u.get("serial"), truck=truck,
                                       description=desc, amount=amount,
                                       approver=str(u.get("approver") or "").upper()))
            continue
        rows.append(Row(id=rid, day=day, sheet=sheet, description=desc, truck=truck, amount=-amount,
                        serial=u.get("serial"), category=str(u.get("item") or ""),
                        approver=str(u.get("approver") or "").strip().upper()))
    return rows, money


def _link_id(link: RowLink) -> str:
    if link.source_id:
        return link.source_id
    key = "|".join(sorted(link.row_ids) + sorted(link.payment_refs) + [link.kind])
    return hashlib.sha1(key.encode()).hexdigest()[:16]


def _local(ts: datetime) -> datetime:
    return ts.astimezone(EAT)


@dataclass
class Layover:
    """The desk's work laid over one analysis."""

    fixed: list[RowLink]
    outside: dict[str, dict[str, Any]]      # row id → override
    not_ours: dict[str, dict[str, Any]]     # ref → override
    state: ProofState


async def lay_over(db: Any, rows: list[Row], payments: list[Payment],
                   overlay: Overlay | None) -> Layover:
    await adopt_saved_drafts(db)  # links made on draft rows follow them once saved
    state = await load_state(db, [r.id for r in rows], [p.ref for p in payments], overlay)
    rows_by_id = {r.id: r for r in rows}
    pays_by_ref = {p.ref: p for p in payments}
    # Payments of manual links that lie outside the loaded window.
    missing = {x for d in state.links for x in d.get("payment_refs", []) if x not in pays_by_ref}
    far: dict[str, float] = {}
    if missing:
        async for d in db.chat_payments.find({"ref": {"$in": list(missing)}}, {"ref": 1, "amount": 1}):
            far[d["ref"]] = float(d.get("amount") or 0)

    def amount(ref: str) -> float:
        return pays_by_ref[ref].amount if ref in pays_by_ref else far.get(ref, 0.0)

    fixed: list[RowLink] = []
    taken: set[str] = set()
    for d in state.links:
        rids = [r for r in d.get("transaction_ids", []) if r in rows_by_id and r not in taken]
        if not rids:
            continue
        refs = list(d.get("payment_refs", []))
        who = d.get("created_by_name") or "desk"
        fixed.append(RowLink(
            kind="manual", row_ids=rids, payment_refs=refs,
            rows_total=round(sum(rows_by_id[r].amount for r in rids), 2),
            paid_total=round(sum(amount(x) for x in refs), 2),
            why=[f"linked by {who}"] + ([str(d["note"])] if d.get("note") else []),
            diff_reason=d.get("diff_reason"), source_id=str(d["_id"]),
        ))
        taken.update(rids)
    outside = {rid: o for rid, o in state.row_status.items()
               if o.get("status") == "outside" and rid in rows_by_id and rid not in taken}
    taken.update(outside)
    # Verified rows keep the link they had (D8), unless a newer action replaced it.
    snaps: dict[str, list[Row]] = defaultdict(list)
    for r in rows:
        if r.verified and r.id not in taken and snapshot_usable(r.proof, state, r.id):
            snaps[str(r.proof.get("link_id"))].append(r)
    for link_id, rs in snaps.items():
        pr = rs[0].proof or {}
        fixed.append(RowLink(
            kind=pr.get("status") if pr.get("status") in FROZEN_KINDS else "exact",
            row_ids=[r.id for r in rs], payment_refs=list(pr.get("refs") or []),
            bill_id=pr.get("bill_id"),
            rows_total=float(pr.get("rows_total") or sum(r.amount for r in rs)),
            paid_total=float(pr.get("paid_total") or sum(amount(x) for x in pr.get("refs") or [])),
            why=list(pr.get("why") or []) + ["frozen at verify"],
            diff_reason=pr.get("diff_reason"), source_id=link_id,
        ))
        taken.update(r.id for r in rs)
    # Payments named after the company (e.g. TAHMEED TANZANIA LTD) are paid
    # to people like any other: "Not ours" is the only way to set one aside.
    not_ours = {ref: o for ref, o in state.pay_status.items() if o.get("status") == "not_ours"}
    return Layover(fixed=fixed, outside=outside, not_ours=not_ours, state=state)


async def analyse(
    db: Any,
    *,
    range_from: str,
    range_to: str,
    rows: list[Row] | None = None,
    use_register: bool = True,
    overlay: Overlay | None = None,
    freeze: bool = True,
    sheet_from: str | None = None,
    sheet_to: str | None = None,
    money: list[dict[str, Any]] | None = None,
    unsaved: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The analysis of a range. ``freeze``: write the snapshot of verified
    rows that have none yet (D8). ``overlay``: changes not written yet.
    ``sheet_from..sheet_to``: the reconciled days whose rows are compared
    (default: the chat range)."""
    result, loaded = await analyse_rows(db, range_from=range_from, range_to=range_to, rows=rows,
                                        use_register=use_register, overlay=overlay,
                                        sheet_from=sheet_from, sheet_to=sheet_to, money=money,
                                        unsaved=unsaved)
    if freeze and use_register and loaded:
        meta = {r.id: {"verified": r.verified, "proof": r.proof} for r in loaded}
        updates = cache_updates(result, meta, frozen_only=True)
        if updates:
            await db.transactions.bulk_write(updates, ordered=False)
    return result


async def analyse_rows(
    db: Any,
    *,
    range_from: str,
    range_to: str,
    rows: list[Row] | None = None,
    use_register: bool = True,
    overlay: Overlay | None = None,
    sheet_from: str | None = None,
    sheet_to: str | None = None,
    money: list[dict[str, Any]] | None = None,
    unsaved: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[Row]]:
    """``range_from..range_to``: the WhatsApp export days (chat side).
    ``sheet_from..sheet_to``: the reconciled register days (register side),
    whatever dates their rows carry; default the chat range."""
    start, end = date.fromisoformat(range_from), date.fromisoformat(range_to)
    sheet_from, sheet_to = sheet_from or range_from, sheet_to or sheet_from or range_to
    unsaved_used = 0
    if rows is None and use_register:
        rows, loaded_money = await load_register(db, date.fromisoformat(sheet_from), date.fromisoformat(sheet_to))
        money = loaded_money if money is None else money
        if unsaved:
            extra_rows, extra_money = await unsaved_lines(db, unsaved, sheet_from, sheet_to)
            unsaved_used = len(extra_rows) + len(extra_money)
            rows = sorted(rows + extra_rows, key=lambda r: (r.sheet, r.serial or 0))
            money = list(money or []) + extra_money
    # The reconciled sheet (or report) decides the entries, whatever date they
    # carry; they are compared with the chat of the export range chosen.
    msgs, bills, payments = await load_chat(db, start, end)
    money_lines = await money_in.apply_marks(db, money or [])

    link_bills(payments, bills)
    payment_msg_ids = {post.msg.id for p in payments for post in p.postings}
    collect_notes(msgs, bills, payment_msg_ids)
    if use_register or rows is not None:
        # Manual links, statuses and rejects apply to report rows too (their
        # ids are ``<report id>:<line>``).
        lay = await lay_over(db, rows or [], payments, overlay)
    else:
        lay = Layover(fixed=[], outside={}, not_ours={}, state=ProofState())
    taken_rows = {rid for lk in lay.fixed for rid in lk.row_ids} | set(lay.outside)
    taken_refs = {x for lk in lay.fixed for x in lk.payment_refs} | set(lay.not_ours)
    pool_rows = [r for r in rows or [] if r.id not in taken_rows]
    pool_pays = [p for p in payments if p.ref not in taken_refs]
    # Paid sheets (the Excel a confirmation paid) first: line by line.
    sheets = await load_paid_sheets(db, range_from, range_to)
    pays_by_ref_all = {p.ref: p for p in payments}
    sheet_results = match_blocks(sheets, [p for p in payments if p.ref not in lay.not_ours],
                                 cash_out_allowance)
    sheet_links = [lk for lk in link_sheets(sheet_results, pool_rows, pays_by_ref_all,
                                            {p.ref for p in pool_pays}, cash_out_allowance)
                   if not rejected(lk.row_ids, lk.payment_refs, lay.state)]
    sheet_rows = {rid for lk in sheet_links for rid in lk.row_ids}
    sheet_refs = {x for lk in sheet_links for x in lk.payment_refs}
    auto = sheet_links + [
        lk for lk in match_register([r for r in pool_rows if r.id not in sheet_rows],
                                    [p for p in pool_pays if p.ref not in sheet_refs], bills)
        if not (lk.payment_refs and rejected(lk.row_ids, lk.payment_refs, lay.state))]
    row_links = lay.fixed + auto
    ours = [p for p in payments if p.ref not in lay.not_ours]

    end_ts = max((m.ts for m in msgs), default=datetime.now(timezone.utc))
    checks = run_checks(
        day_from=range_from, day_to=range_to, msgs=msgs, bills=bills, payments=ours,
        rows=[r for r in rows if r.id not in lay.outside] if rows is not None else None,
        row_links=row_links, end=end_ts,
    )

    def in_range(day: str) -> bool:
        return range_from <= day <= range_to

    checks += sheet_checks(sheet_results, sheets, pays_by_ref_all, in_range)
    checks.sort(key=lambda c: SEVERITY_ORDER.get(c.severity, 9))
    sheet_by_ref = {br.ref: br for br in sheet_results if br.ref}

    # ---- rows
    row_link: dict[str, RowLink] = {}
    for link in row_links:
        for rid in link.row_ids:
            row_link[rid] = link
    pay_by_ref = {p.ref: p for p in payments}
    bill_by_id = {b.id: b for b in bills}

    def file_count(link: RowLink | None) -> int:
        """Files on the bill and payment messages of a link (Register PROOF column)."""
        if link is None:
            return 0
        names: set[str] = set()
        bill = bill_by_id.get(link.bill_id or "")
        if bill is not None:
            names.update(bill.msg.files)
        for ref in link.payment_refs:
            pay = pay_by_ref.get(ref)
            if pay is not None:
                for post in pay.postings:
                    names.update(post.msg.files)
        return len(names)

    row_docs = []
    for r in rows or []:
        link = row_link.get(r.id)
        out = lay.outside.get(r.id)
        if out is not None:
            row_docs.append({
                "id": r.id, "day": r.day, "sheet": r.sheet, "serial": r.serial, "truck": r.truck,
                "description": r.description, "amount": r.amount, "payee": r.payee,
                "approver": r.approver,
                "status": "outside", "status_label": ROW_STATUS["outside"], "link_id": None,
                "payment_refs": [], "bill_id": None,
                "why": [f"marked by {out.get('created_by_name') or 'desk'}"]
                + ([str(out["note"])] if out.get("note") else []),
                "group_size": 0, "group_index": 0, "files": 0, "verified": r.verified,
                "note": out.get("note") or "", "override_file": out.get("file_sha256"),
            })
            continue
        row_docs.append({
            "id": r.id, "day": r.day, "sheet": r.sheet, "serial": r.serial, "truck": r.truck,
            "description": r.description, "amount": r.amount, "payee": r.payee,
                "approver": r.approver,
            "status": link.kind if link else "none",
            "status_label": ROW_STATUS[link.kind if link else "none"],
            "link_id": _link_id(link) if link else None,
            "payment_refs": link.payment_refs if link else [],
            "bill_id": link.bill_id if link else None,
            "why": link.why if link else [],
            "group_size": len(link.row_ids) if link else 0,
            "group_index": link.row_ids.index(r.id) + 1 if link else 0,
            "files": file_count(link),
            "verified": r.verified,
            "frozen": bool(link is not None and "frozen at verify" in link.why),
        })

    # ---- payments
    refs_rows: dict[str, list[RowLink]] = defaultdict(list)
    for link in row_links:
        for ref in link.payment_refs:
            refs_rows[ref].append(link)
    pay_docs = []
    for p in payments:
        day = p.first.msg.day
        if not in_range(day):
            continue
        links = refs_rows.get(p.ref, [])
        n_rows = sum(len(lk.row_ids) for lk in links)
        if p.ref in lay.not_ours:
            status, label = "not_ours", "Not ours"
        elif links:
            status = "linked"
            first_row = next((r for r in rows or [] if r.id == links[0].row_ids[0]), None)
            label = (first_row.truck or first_row.description[:20]) if n_rows == 1 and first_row else f"{n_rows} rows"
        else:
            status, label = "not_linked", "Not linked"
        local = _local(p.ts)
        pay_docs.append({
            "ref": p.ref, "day": day, "time": local.strftime("%H:%M"),
            "posted_by": p.posted_by, "payee": p.payee, "acct": p.acct, "phone": p.phone,
            "channel": p.channel, "amount": p.amount, "fee": p.fee, "commission": p.commission,
            "control_no": p.control_no, "status": status,
            "link_label": label, "row_count": n_rows,
            "link_ids": [_link_id(lk) for lk in links],
            "bill_id": p.bill.id if p.bill else None, "bill_link": p.link, "why": p.why,
            "reposted": len(p.postings) > 1,
            "message_ids": [post.msg.id for post in p.postings],
            "selcom_seq": p.selcom_seq, "selcom_seq_of": p.selcom_seq_of,
            "text_trimmed": p.text_trimmed,
            "sheet": ({"sheet_id": sheet_by_ref[p.ref].sheet_id, "name": sheet_by_ref[p.ref].sheet_name,
                       "title": sheet_by_ref[p.ref].block.title, "lines": len(sheet_by_ref[p.ref].block.lines),
                       "amount": sheet_by_ref[p.ref].block.amount}
                      if p.ref in sheet_by_ref else None),
            "note": (lay.state.pay_status.get(p.ref) or {}).get("note") or "",
            "override": "not_ours" if p.ref in lay.not_ours else None,
        })

    # ---- bills
    bill_docs = []
    for b in bills:
        if not in_range(b.msg.day):
            continue
        local = _local(b.msg.ts)
        bill_docs.append({
            "id": b.id, "day": b.msg.day, "time": local.strftime("%H:%M"),
            "requester": b.requester, "amount": b.amount, "amount_rule": b.amount_rule,
            "category": b.category, "trucks": b.trucks, "phones": b.phones,
            "controls": b.controls, "approved": b.approved, "cash_out": b.cash_out,
            "status": b.status, "paid": b.paid, "payment_refs": [p.ref for p in b.pays],
            "links": [p.link for p in b.pays], "notes": b.notes,
            "text": b.text[:400],
        })

    # ---- totals
    # "Not ours" payments are listed but left out of every total.
    in_pays = [p for p in payments if in_range(p.first.msg.day) and p.ref not in lay.not_ours]
    chat_paid = sum(p.amount for p in in_pays)
    fees = sum(p.fee for p in in_pays)
    commission = sum(p.commission for p in in_pays)
    cash_out = 0.0
    for b in bills:
        if in_range(b.msg.day) and b.pays and b.cash_out:
            d = b.paid - b.amount
            if 0 < d <= max(12_000, b.amount * 0.035):
                cash_out += d
    counted = {p.ref for b in bills if b.cash_out for p in b.pays}
    for link in row_links:
        if link.diff_reason == "cash-out" and not set(link.payment_refs) & counted:
            cash_out += max(0.0, link.difference)
    # Every row of the reconciled day(s) counts, back-dated ones included.
    register_total = sum(r.amount for r in rows or [])
    linked_rows = [r for r in rows or [] if r.id in row_link and row_link[r.id].kind != "waiting"]
    # Rows the desk marked as paid outside the group count as explained.
    explained = sum(r.amount for r in rows or [] if r.id in lay.outside)
    linked_amount = sum(r.amount for r in linked_rows) + explained
    rows_open = [r for r in rows or []
                 if r.id not in lay.outside and (r.id not in row_link or row_link[r.id].kind == "waiting")]
    pays_open = [d for d in pay_docs if d["status"] == "not_linked"]
    by = lambda key: _sum_by(in_pays, key)  # noqa: E731
    totals = {
        "register_total": round(register_total, 2),
        "register_rows": len(rows or []),
        "rows_without_truck": sum(1 for r in rows or [] if not r.trucks),
        "chat_paid": round(chat_paid, 2),
        "confirmations": len(in_pays),
        "difference": round(register_total - chat_paid, 2) if rows is not None else None,
        "charges": round(fees + cash_out, 2),
        "fees": round(fees, 2),
        "cash_out": round(cash_out, 2),
        "commission": round(commission, 2),
        "coverage": round(linked_amount / register_total, 4) if register_total else None,
        "rows_not_linked": len(rows_open),
        "sheet_lines_missing": sum(br.to_doc()["missing"] for br in sheet_results if br.ref),
        "rows_outside": len(lay.outside),
        "payments_not_ours": sum(1 for p in payments if p.ref in lay.not_ours and in_range(p.first.msg.day)),
        "rows_not_linked_amount": round(sum(r.amount for r in rows_open), 2),
        "payments_not_linked": len(pays_open),
        "payments_not_linked_amount": round(sum(d["amount"] for d in pays_open), 2),
        "unexplained": round(
            sum(r.amount for r in rows_open) + sum(d["amount"] for d in pays_open), 2
        ),
        "by_poster": by(lambda p: p.posted_by),
        "by_channel": by(lambda p: p.channel),
        "by_category": by(lambda p: p.bill.category if p.bill else "NO BILL"),
        "by_day": by(lambda p: p.first.msg.day),
        **money_in.totals(money_lines),
        # The sheet's own bottom line: paid out less money in (negative = out).
        "register_net": round(-register_total + sum(float(m["amount"]) for m in money_lines), 2),
    }

    check_docs = [c.to_doc() for c in checks]
    severity_counts = {s: 0 for s in SEVERITY_ORDER}
    type_counts: dict[str, int] = defaultdict(int)
    for c in check_docs:
        severity_counts[c["severity"]] += 1
        type_counts[c["type"]] += 1

    return {
        "range_from": range_from,
        "range_to": range_to,
        "sheet_from": sheet_from,
        "sheet_to": sheet_to,
        "money_in": money_lines,
        "unsaved_rows": unsaved_used,
        "register_source": "register" if use_register else "report",
        "manual_links": len(lay.state.links),
        "totals": totals,
        "rows": row_docs,
        "payments": pay_docs,
        "bills": bill_docs,
        "links": [
            {
                "id": _link_id(lk), "kind": lk.kind, "row_ids": lk.row_ids,
                "payment_refs": lk.payment_refs, "bill_id": lk.bill_id,
                "rows_total": lk.rows_total, "paid_total": lk.paid_total,
                "difference": lk.difference, "diff_reason": lk.diff_reason, "why": lk.why,
            }
            for lk in row_links
        ],
        "checks": check_docs,
        "paid_sheets": [
            {"id": str(sh["_id"]), "name": sh.get("name") or "", "source": sh.get("source") or "",
             "day_from": sh.get("day_from"), "day_to": sh.get("day_to"),
             "created_by_name": sh.get("created_by_name") or "",
             "blocks": [br.to_doc() for br in sheet_results if br.sheet_id == str(sh["_id"])]}
            for sh in sheets
        ],
        "check_counts": {
            "by_severity": severity_counts,
            "by_type": [
                {"type": t, "label": LABELS.get(t, t), "count": n}
                for t, n in sorted(type_counts.items(), key=lambda kv: -kv[1])
            ],
        },
    }, list(rows or [])


def _sum_by(payments: list[Payment], key) -> list[dict[str, Any]]:
    acc: dict[str, list[float]] = defaultdict(lambda: [0, 0.0])
    for p in payments:
        k = key(p) or "—"
        acc[k][0] += 1
        acc[k][1] += p.amount
    return [
        {"key": k, "count": int(n), "amount": round(a, 2)}
        for k, (n, a) in sorted(acc.items(), key=lambda kv: -kv[1][1])
    ]
