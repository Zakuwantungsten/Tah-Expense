"""Manual proof work of the desk (Phase 5): links, unlinks, statuses, freeze.

Nothing here is ever deleted (D7). Two append-only collections:

* ``proof_links``: ``kind`` ``manual`` (rows ↔ payments chosen by the desk,
  D6 many-to-many) or ``reject`` (an automatic link the desk unlinked: the
  same row/payment pair is never linked automatically again). A newer link
  that shares a row or payment supersedes the older one (``status``
  ``active`` → ``superseded`` with who, when and why).
* ``proof_overrides``: ``kind`` ``status`` (row *outside* the group; payment
  *not ours*; ``clear`` ends one; an old *internal* mark is no longer used) or ``reopen`` (an
  accountant unfreezes verified rows for a while, D8).

The analysis lays this state over the automatic matching. Every action then
rebuilds the row cache ``transactions.proof`` of the days it touched, in the
same Mongo transaction as the writes where the server supports one (Atlas
replica set); on a standalone server (local dev) the writes run in order.

Freeze (D8): once a row is verified, its link is kept as it was
(``transactions.proof.frozen``). Changing it needs an accountant *reopen*;
the newer action then replaces the snapshot.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from bson import ObjectId
from pymongo import ASCENDING, IndexModel, UpdateOne

from .report import sheet_days

LINKS = "proof_links"
OVERRIDES = "proof_overrides"

DIFF_REASONS = {
    "cash-out": "Cash-out / withdrawal fee",
    "deduction": "Deduction on bill",
    "partial": "Partial payment",
    "other": "Other (explain)",
}
ROW_STATUSES = {"outside": "Paid outside group"}
PAYMENT_STATUSES = {"not_ours": "Not ours"}
REOPEN_HOURS = 2
MAX_ACTION_DAYS = 7  # rows and payments of one action lie within a week


class ProofActionError(ValueError):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(ts: Any) -> datetime | None:
    if not isinstance(ts, datetime):
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


async def ensure_indexes(db: Any) -> None:
    await db[LINKS].create_indexes([
        IndexModel([("transaction_ids", ASCENDING), ("status", ASCENDING)], name="tx_status"),
        IndexModel([("payment_refs", ASCENDING), ("status", ASCENDING)], name="ref_status"),
        IndexModel([("created_at", ASCENDING)], name="created"),
    ])
    await db[OVERRIDES].create_indexes([
        IndexModel([("target", ASCENDING), ("target_id", ASCENDING), ("active", ASCENDING)],
                   name="target_active"),
        IndexModel([("created_at", ASCENDING)], name="created"),
    ])


# ───────────────────────────────────────────────────────────── state


@dataclass
class ProofState:
    """Active manual work touching a set of rows and payments."""

    links: list[dict[str, Any]] = field(default_factory=list)    # kind manual
    rejects: list[dict[str, Any]] = field(default_factory=list)  # kind reject
    row_status: dict[str, dict[str, Any]] = field(default_factory=dict)  # tx id → override
    pay_status: dict[str, dict[str, Any]] = field(default_factory=dict)  # ref → override

    def newest_touch(self, row_id: str, refs: list[str]) -> datetime | None:
        """Newest manual action on a row (or its payments): beats a frozen snapshot."""
        times: list[datetime] = []
        for d in self.links + self.rejects:
            if row_id in d.get("transaction_ids", []) or set(refs) & set(d.get("payment_refs", [])):
                t = _aware(d.get("created_at"))
                if t:
                    times.append(t)
        o = self.row_status.get(row_id)
        if o and _aware(o.get("created_at")):
            times.append(_aware(o["created_at"]))
        return max(times) if times else None


@dataclass
class Overlay:
    """Changes not written yet: the analysis sees them as if they were."""

    add: list[dict[str, Any]] = field(default_factory=list)  # link or override docs
    drop: set[Any] = field(default_factory=set)  # ids made inactive / superseded


async def load_state(db: Any, row_ids: list[str], refs: list[str],
                     overlay: Overlay | None = None) -> ProofState:
    state = ProofState()
    if not row_ids and not refs:
        return state
    drop = overlay.drop if overlay else set()
    docs = [d async for d in db[LINKS].find({
        "status": "active",
        "$or": [{"transaction_ids": {"$in": row_ids}}, {"payment_refs": {"$in": refs}}],
    }).sort("created_at", ASCENDING)]
    ovs = [o async for o in db[OVERRIDES].find({
        "active": True, "kind": "status",
        "$or": [{"target": "row", "target_id": {"$in": row_ids}},
                {"target": "payment", "target_id": {"$in": refs}}],
    }).sort("created_at", ASCENDING)]
    for extra in overlay.add if overlay else []:
        (ovs if extra.get("kind") == "status" else docs).append(extra)
    for d in docs:
        if d["_id"] in drop or d.get("status") != "active":
            continue
        (state.rejects if d.get("kind") == "reject" else state.links).append(d)
    for o in ovs:
        if o["_id"] in drop or not o.get("active"):
            continue
        target = state.row_status if o["target"] == "row" else state.pay_status
        if o.get("status") == "clear":
            target.pop(o["target_id"], None)
        else:
            target[o["target_id"]] = o
    return state


def snapshot_usable(row_proof: dict[str, Any] | None, state: ProofState, row_id: str) -> bool:
    """A verified row's frozen link stands unless a newer manual action exists."""
    if not row_proof or not row_proof.get("frozen") or not row_proof.get("refs"):
        return False
    frozen_at = _aware(row_proof.get("frozen_at"))
    touched = state.newest_touch(row_id, list(row_proof.get("refs") or []))
    return not (touched and frozen_at and touched > frozen_at)


def rejected(row_ids: list[str], refs: list[str], state: ProofState) -> bool:
    """True when an automatic link pairs a row and a payment the desk unlinked."""
    for d in state.rejects:
        if set(row_ids) & set(d.get("transaction_ids", [])) and set(refs) & set(d.get("payment_refs", [])):
            return True
    return False


# ───────────────────────────────────────────────────────────── row cache


def cache_doc(row: dict[str, Any], link: dict[str, Any] | None, *, verified: bool,
              previous: dict[str, Any] | None, at: datetime) -> dict[str, Any]:
    """``transactions.proof`` for one analysis row."""
    linked = row["status"] not in ("none", "waiting", "outside")
    keep_frozen_at = (
        previous and previous.get("frozen") and previous.get("link_id") == row.get("link_id")
        and previous.get("frozen_at")
    )
    doc = {
        "status": row["status"],
        "link_id": row.get("link_id"),
        "refs": list(row.get("payment_refs") or []),
        "bill_id": row.get("bill_id"),
        "why": list(row.get("why") or []),
        "linked_amount": float(row.get("amount") or 0) if linked else 0.0,
        "group_row_ids": list((link or {}).get("row_ids") or [row["id"]]),
        "rows_total": (link or {}).get("rows_total"),
        "paid_total": (link or {}).get("paid_total"),
        "diff_reason": (link or {}).get("diff_reason"),
        "frozen": bool(verified and linked),
        "frozen_at": (keep_frozen_at or at) if verified and linked else None,
        "updated_at": at,
    }
    return doc


def cache_updates(result: dict[str, Any], meta: dict[str, dict[str, Any]], *,
                  only: set[str] | None = None, frozen_only: bool = False) -> list[UpdateOne]:
    """Row cache writes for an analysis. ``frozen_only``: just verified rows
    whose snapshot is missing or different (the lazy freeze on reading)."""
    at = now()
    links = {lk["id"]: lk for lk in result.get("links") or []}
    out: list[UpdateOne] = []
    for row in result.get("rows") or []:
        rid = row["id"]
        if only is not None and rid not in only:
            continue
        info = meta.get(rid)
        if info is None or not ObjectId.is_valid(rid):
            continue
        prev = info.get("proof")
        doc = cache_doc(row, links.get(row.get("link_id") or ""), verified=info.get("verified", False),
                        previous=prev, at=at)
        if frozen_only:
            if not doc["frozen"]:
                continue
            if prev and prev.get("frozen") and prev.get("link_id") == doc["link_id"]:
                continue
        out.append(UpdateOne({"_id": ObjectId(rid)}, {"$set": {"proof": doc}}))
    return out


# ───────────────────────────────────────────────────────────── atomic writes

_TXN_SUPPORT: dict[int, bool] = {}


async def supports_transactions(client: Any) -> bool:
    key = id(client)
    if key not in _TXN_SUPPORT:
        try:
            hello = await client.admin.command("hello")
            _TXN_SUPPORT[key] = bool(hello.get("setName") or hello.get("msg") == "isdbgrid")
        except Exception:  # noqa: BLE001
            _TXN_SUPPORT[key] = False
    return _TXN_SUPPORT[key]


async def atomic(db: Any, writes: Callable[[Any], Awaitable[None]]) -> bool:
    """Run ``writes(session)`` in one transaction when the server can.

    Returns True when a transaction was used.
    """
    client = db.client
    if await supports_transactions(client):
        async with client.start_session() as session:
            async with await session.start_transaction():
                await writes(session)
        return True
    await writes(None)
    return False


# ───────────────────────────────────────────────────────────── validation


def is_frozen(tx: dict[str, Any], reopens: dict[str, datetime], at: datetime) -> bool:
    if not tx.get("verified"):
        return False
    until = reopens.get(str(tx["_id"]))
    return not (until and until > at)


async def active_reopens(db: Any, tx_ids: list[str]) -> dict[str, datetime]:
    out: dict[str, datetime] = {}
    async for o in db[OVERRIDES].find({"kind": "reopen", "target": "row", "target_id": {"$in": tx_ids}}):
        until = _aware(o.get("expires_at"))
        if until and (o["target_id"] not in out or until > out[o["target_id"]]):
            out[o["target_id"]] = until
    return out


def is_report_row(row_id: str) -> bool:
    """``<report id>:<line>``: a payment line of a kept report Excel (not the register)."""
    head, sep, line = str(row_id).rpartition(":")
    return bool(sep and head and line.isdigit())


async def load_report_rows(db: Any, row_ids: list[str], *, money_in: bool = False) -> list[dict[str, Any]]:
    """Report lines shaped like register rows (``_id``, ``date``, ``amount`` < 0).

    They are linked like register rows; they are never verified, so never frozen."""
    wanted: dict[str, set[int]] = {}
    for rid in row_ids:
        head, _, line = rid.rpartition(":")
        wanted.setdefault(head, set()).add(int(line))
    out = []
    for report_id, lines in wanted.items():
        rep = await db.proof_reports.find_one({"_id": report_id}, {"rows": 1})
        all_rows = (rep or {}).get("rows") or []
        found = {int(r["line"]): r for r in all_rows if int(r.get("line") or 0) in lines}
        # Back-dated lines count on their sheet's (reconciled) day, as in the analysis.
        days = sheet_days(all_rows)
        for line in sorted(lines):
            r = found.get(line)
            # Payments are negative; money-in lines (positive) only for their marks.
            tzs = None if r is None or r.get("tzs") is None else float(r["tzs"])
            if tzs is None or tzs == 0 or (tzs > 0 and not money_in):
                raise ProofActionError(404, "not_found", "A report row was not found")
            out.append({
                "_id": f"{report_id}:{line}", "date": datetime.fromisoformat(r["day"]),
                "import_primary_date": datetime.fromisoformat(days.get(line, r["day"])),
                "amount": float(r["tzs"]), "currency": "TZS", "verified": False,
                "description": r.get("description") or "", "report": True,
            })
    return out


UNSAVED = "unsaved:"


def draft_doc(crid: str, row: dict[str, Any] | None) -> dict[str, Any]:
    """A row of the desk PC's unsaved register draft, shaped like a register row."""
    row = row or {}
    day = str(row.get("day") or row.get("sheet") or "1970-01-01")
    sheet = str(row.get("sheet") or day)
    return {"_id": UNSAVED + crid, "amount": float(row.get("amount") or 0), "verified": False, "unsaved": True,
            "date": datetime.fromisoformat(day).replace(tzinfo=timezone.utc),
            "import_primary_date": datetime.fromisoformat(sheet).replace(tzinfo=timezone.utc),
            "description": row.get("description") or ""}


async def load_transactions(db: Any, tx_ids: list[str], *, money_in: bool = False,
                            unsaved: dict[str, dict[str, Any]] | None = None,
                            strict: bool = True) -> list[dict[str, Any]]:
    """Register rows by id; report lines (``<report id>:<line>``) too.
    ``money_in``: report lines may be money in as well (status marks).

    ``unsaved``: the desk PC's draft rows (``client_row_id`` → row) the
    request carries; a link may hold them (``unsaved:<client_row_id>``) and is
    moved onto the saved row once the register is saved (``adopt_saved_drafts``).
    Without the row (``strict`` off) it is still accepted, for the rest of an
    older link."""
    drafts = [str(t) for t in tx_ids if str(t).startswith(UNSAVED)]
    out: list[dict[str, Any]] = []
    if drafts:
        if unsaved is None:
            raise ProofActionError(409, "row_unsaved",
                                   "This register row is not saved yet: save the register, then mark it")
        for t in drafts:
            crid = t[len(UNSAVED):]
            if crid not in unsaved and strict:
                raise ProofActionError(409, "row_unsaved",
                                       "A register row is not saved yet and not in this PC's draft any more: "
                                       "refresh Proof")
            out.append(draft_doc(crid, unsaved.get(crid)))
        tx_ids = [t for t in tx_ids if not str(t).startswith(UNSAVED)]
    if not tx_ids:
        return out
    return out + await _load_saved(db, tx_ids, money_in=money_in)


async def adopt_saved_drafts(db: Any) -> int:
    """Links made on draft rows (``unsaved:<client_row_id>``) follow the rows
    once the register is saved: their ids become the saved rows' ids."""
    docs = [d async for d in db[LINKS].find(
        {"status": "active", "transaction_ids": {"$regex": "^" + UNSAVED}}, {"transaction_ids": 1})]
    if not docs:
        return 0
    crids = {t[len(UNSAVED):] for d in docs for t in d["transaction_ids"] if str(t).startswith(UNSAVED)}
    saved = {}
    async for t in db.transactions.find({"client_row_id": {"$in": list(crids)}, "trashed": {"$ne": True}},
                                        {"client_row_id": 1}):
        saved.setdefault(t["client_row_id"], str(t["_id"]))
    n = 0
    for d in docs:
        ids = [saved.get(t[len(UNSAVED):], t) if str(t).startswith(UNSAVED) else t for t in d["transaction_ids"]]
        if ids != d["transaction_ids"]:
            await db[LINKS].update_one({"_id": d["_id"]}, {"$set": {"transaction_ids": ids}})
            n += 1
    return n


async def _load_saved(db: Any, tx_ids: list[str], *, money_in: bool = False) -> list[dict[str, Any]]:
    report_ids = [t for t in tx_ids if is_report_row(t)]
    tx_ids = [t for t in tx_ids if not is_report_row(t)]
    from_report = await load_report_rows(db, report_ids, money_in=money_in) if report_ids else []
    if not tx_ids:
        return from_report
    oids = [ObjectId(t) for t in tx_ids if ObjectId.is_valid(t)]
    if len(oids) != len(tx_ids):
        raise ProofActionError(422, "bad_transaction_id", "Not a register row id")
    docs = [d async for d in db.transactions.find(
        {"_id": {"$in": oids}},
        {"date": 1, "import_primary_date": 1, "amount": 1, "currency": 1, "verified": 1, "proof": 1,
         "trashed": 1, "description": 1},
    )]
    if len(docs) != len(set(oids)):
        raise ProofActionError(404, "not_found", "A register row was not found")
    for d in docs:
        if d.get("trashed"):
            raise ProofActionError(409, "row_trashed", "A register row is in the trash")
        if not isinstance(d.get("date"), datetime):
            raise ProofActionError(422, "row_without_date", "A register row has no date")
    return docs + from_report


async def load_payments(db: Any, refs: list[str]) -> list[dict[str, Any]]:
    docs = [d async for d in db.chat_payments.find(
        {"ref": {"$in": refs}}, {"ref": 1, "day": 1, "amount": 1, "payee": 1})]
    if len({d["ref"] for d in docs}) != len(set(refs)):
        raise ProofActionError(404, "not_found", "A chat payment was not found")
    return docs


def check_frozen(txs: list[dict[str, Any]], reopens: dict[str, datetime]) -> None:
    at = now()
    frozen = [str(t["_id"]) for t in txs if is_frozen(t, reopens, at)]
    if frozen:
        raise ProofActionError(
            409, "proof_frozen",
            f"{len(frozen)} row(s) are verified: their proof is frozen. Reopen them first (accountant).",
        )


async def frozen_holders(db: Any, refs: list[str]) -> list[dict[str, Any]]:
    """Verified rows whose frozen proof holds one of these payments."""
    if not refs:
        return []
    return [d async for d in db.transactions.find(
        {"proof.frozen": True, "proof.refs": {"$in": refs}},
        {"date": 1, "import_primary_date": 1, "verified": 1, "proof": 1})]


def day_span(days: list[str]) -> tuple[str, str]:
    lo, hi = min(days), max(days)
    if (datetime.fromisoformat(hi) - datetime.fromisoformat(lo)).days + 1 > MAX_ACTION_DAYS:
        raise ProofActionError(422, "range_too_long",
                               f"Rows and payments of one action must lie within {MAX_ACTION_DAYS} days")
    return lo, hi


def actor_fields(actor: dict[str, Any]) -> dict[str, Any]:
    return {
        "created_by": str(actor.get("_id") or ""),
        "created_by_name": actor.get("full_name") or actor.get("username") or "",
        "created_at": now(),
    }


def supersede_set(by: Any, reason: str, actor: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": "superseded",
        "superseded_by": by,
        "superseded_at": now(),
        "superseded_by_name": actor.get("full_name") or actor.get("username") or "",
        "superseded_reason": reason,
    }


def reopen_doc(tx_id: str, reason: str, actor: dict[str, Any]) -> dict[str, Any]:
    at = now()
    return {
        "_id": ObjectId(), "kind": "reopen", "target": "row", "target_id": tx_id,
        "reason": reason, "active": True, "expires_at": at + timedelta(hours=REOPEN_HOURS),
        **actor_fields(actor),
    }


__all__ = [
    "DIFF_REASONS", "LINKS", "OVERRIDES", "PAYMENT_STATUSES", "ROW_STATUSES", "Overlay",
    "ProofActionError", "ProofState", "atomic", "cache_updates", "load_state",
    "rejected", "snapshot_usable",
]
