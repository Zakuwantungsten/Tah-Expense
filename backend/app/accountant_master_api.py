"""Accountant Master Expenses routes (Phase 4.1–4.2)."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from datetime import date, datetime
from typing import Annotated, Any

from bson import ObjectId
from fastapi import APIRouter, Depends, Query, Request
from pymongo import UpdateOne

from .accountant_master_ops import (
    MASTER_COL_FIELDS,
    MASTER_EDIT_FILTER,
    build_master_query,
    exclude_supplier_payments,
    fmt_master_amount,
    ledger_sort_clauses,
    master_amount_labels,
    master_base_match,
    master_period_clause,
    master_receipt_label,
    master_short_name,
    master_year_bounds,
    merge_and_clauses,
    parse_column_filters_json,
    parse_master_filter_amount,
    parse_master_filter_date,
    prepare_master_updates,
    sum_amount_if_currency,
)
from .dependencies import require_roles
from .errors import ApiError
from .schemas import (
    BulkMasterPatchRequest,
    BulkMasterUpdateRequest,
    MasterPatchRequest,
)
from .receipt_ops import schedule_receipt_side_effects
from .receipt_storage import resolve_attachments_directory
from .security import utcnow
from .serialization import json_safe, object_id
from .mongo_async import aggregate_list

master = APIRouter(prefix="/master", tags=["accountant"])

Manager = Annotated[dict[str, Any], Depends(require_roles("admin", "accountant"))]

_RECEIPT_SIDE_EFFECT_FIELDS = frozenset(
    {
        "ownership",
        "category_id",
        "category_name",
        "item",
        "payee",
        "receipt_status",
        "attachments",
        "date",
    }
)


def _database(request: Request) -> Any:
    return request.app.state.database.db


async def _schedule_master_receipt_effects(
    request: Request, tx_ids: list[ObjectId], fields: set[str] | frozenset[str]
) -> None:
    if not tx_ids or not _RECEIPT_SIDE_EFFECT_FIELDS.intersection(fields):
        return
    db = _database(request)
    settings = request.app.state.settings
    try:
        base = await resolve_attachments_directory(settings, db)
    except Exception:
        base = None
    schedule_receipt_side_effects(settings, db, base, tx_ids)


def _parse_optional_dt(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.replace(tzinfo=None)
    return value


def _normalize_user_id(value: Any) -> ObjectId | None:
    if value is None:
        return None
    if isinstance(value, ObjectId):
        return value
    try:
        return object_id(str(value))
    except ValueError:
        return None


# Supplier category names change rarely; every Master request (page, count,
# totals, ▾ values) needs them, so cache briefly per process.
_SUPPLIER_CACHE_TTL = 60.0
# (db object, fetched_at, names) — identity check, never a reused id().
_supplier_cache: list[tuple[Any, float, list[str]]] = []

_master_index_task: asyncio.Task | None = None


async def _ensure_master_index(db: Any) -> None:
    """Best-effort ledger index (migrate.py is authoritative). Safe to repeat."""
    try:
        await db.transactions.create_index(
            [("date", -1), ("created_at", -1)],
            name="master_verified_date",
            partialFilterExpression={"verified": True},
        )
    except Exception:
        pass


def _schedule_master_index(db: Any) -> None:
    global _master_index_task
    if _master_index_task is not None:
        return
    try:
        _master_index_task = asyncio.get_running_loop().create_task(
            _ensure_master_index(db)
        )
    except RuntimeError:
        pass


async def _supplier_names_lower(db: Any) -> list[str]:
    now = time.monotonic()
    if _supplier_cache:
        cached_db, fetched_at, cached = _supplier_cache[0]
        if cached_db is db and now - fetched_at < _SUPPLIER_CACHE_TTL:
            return cached
    try:
        docs = await db.categories.find(
            {"is_supplier": True, "active": {"$ne": False}},
            {"name": 1},
        ).to_list(length=None)
    except Exception:
        return []
    names: list[str] = []
    for doc in docs:
        name = str(doc.get("name") or "").strip().lower()
        if name:
            names.append(name)
    _supplier_cache[:] = [(db, now, names)]
    return names


async def _cashier_names_map(db: Any, cashier_ids: list[ObjectId]) -> dict[ObjectId, str]:
    if not cashier_ids:
        return {}
    docs = await db.users.find(
        {"_id": {"$in": list(set(cashier_ids))}},
        {"_id": 1, "full_name": 1, "username": 1},
    ).to_list(length=None)
    out: dict[ObjectId, str] = {}
    for doc in docs:
        name = (doc.get("full_name") or "").strip()
        if not name:
            name = (doc.get("username") or "").strip()
        out[doc["_id"]] = name or "Unknown cashier"
    return out


async def _resolve_cashier_ids(
    db: Any, short_names: list[str], base_query: dict[str, Any]
) -> list[ObjectId]:
    wanted = {s.strip() for s in short_names if s and s.strip() and s.strip() != "—"}
    if not wanted:
        return []
    ids = await db.transactions.distinct("cashier_id", base_query)
    oids = [oid for oid in (_normalize_user_id(i) for i in ids) if oid is not None]
    if not oids:
        return []
    names = await _cashier_names_map(db, oids)
    matched: list[ObjectId] = []
    for cid, full in names.items():
        label = master_short_name(full)
        if label in wanted or (full or "").strip() in wanted:
            matched.append(cid)
    return matched


async def _master_query(
    request: Request,
    *,
    year: int | None,
    month: int,
    search: str,
    truck: str,
    category: str,
    receipt: str,
    description: str,
    date_from: datetime | None,
    date_to: datetime | None,
    column_filters_raw: str,
) -> dict[str, Any]:
    db = _database(request)
    _schedule_master_index(db)
    filters = parse_column_filters_json(column_filters_raw)
    cashier_names = list(filters.pop("cashier", []) or [])
    suppliers = await _supplier_names_lower(db)
    base = build_master_query(
        year=year,
        month=month,
        search=search,
        truck=truck,
        category=category,
        receipt=receipt,
        description=description,
        date_from=_parse_optional_dt(date_from),
        date_to=_parse_optional_dt(date_to),
        column_filters=filters or None,
    )
    base = exclude_supplier_payments(base, suppliers)
    if not cashier_names:
        return base
    ids = await _resolve_cashier_ids(db, cashier_names, base)
    if not ids:
        return {**base, "cashier_id": {"$in": []}}
    resolved = build_master_query(
        year=year,
        month=month,
        search=search,
        truck=truck,
        category=category,
        receipt=receipt,
        description=description,
        date_from=_parse_optional_dt(date_from),
        date_to=_parse_optional_dt(date_to),
        column_filters=filters or None,
        cashier_ids=ids,
    )
    return exclude_supplier_payments(resolved, suppliers)


def _common_filters(
    year: int | None,
    month: int,
    search: str,
    truck: str,
    category: str,
    receipt: str,
    description: str,
    date_from: datetime | None,
    date_to: datetime | None,
    column_filters: str,
) -> dict[str, Any]:
    return {
        "year": year,
        "month": month,
        "search": search,
        "truck": truck,
        "category": category,
        "receipt": receipt,
        "description": description,
        "date_from": date_from,
        "date_to": date_to,
        "column_filters_raw": column_filters,
    }


@master.get("")
async def list_master(
    request: Request,
    _manager: Manager,
    year: int | None = Query(None, ge=2000, le=2100),
    month: int = Query(0, ge=0, le=12),
    search: str = "",
    truck: str = "",
    category: str = "",
    receipt: str = "",
    description: str = "",
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    column_filters: str = "",
    sort_field: str = "date",
    sort_asc: bool = False,
    limit: int = Query(50, ge=1, le=2000),
    skip: int = Query(0, ge=0),
    include_total: bool = Query(
        True,
        description="False on scroll pages: the client already has the total",
    ),
) -> dict:
    query = await _master_query(
        request, **_common_filters(
            year, month, search, truck, category, receipt, description,
            date_from, date_to, column_filters,
        )
    )
    sort = ledger_sort_clauses(sort_field, sort_asc)
    db = _database(request)

    async def _page() -> list[dict]:
        return (
            await db.transactions.find(query)
            .sort(sort)
            .skip(skip)
            .limit(limit)
            .to_list(length=limit)
        )

    async def _total() -> int | None:
        if not include_total:
            return None
        return int(await db.transactions.count_documents(query))

    # Page + real match count run concurrently (one RTT for the client).
    docs, total = await asyncio.gather(_page(), _total())
    cashier_oids: list[ObjectId] = []
    for doc in docs:
        oid = _normalize_user_id(doc.get("cashier_id"))
        if oid is not None:
            cashier_oids.append(oid)
    names_map = await _cashier_names_map(db, cashier_oids)
    cashier_names = {
        str(oid): names_map.get(oid, "Unknown cashier")
        for oid in set(cashier_oids)
    }
    out: dict[str, Any] = {
        "items": json_safe(docs),
        "cashier_names": cashier_names,
    }
    if total is not None:
        out["total"] = total
    return out


@master.get("/count")
async def count_master(
    request: Request,
    _manager: Manager,
    year: int | None = Query(None, ge=2000, le=2100),
    month: int = Query(0, ge=0, le=12),
    search: str = "",
    truck: str = "",
    category: str = "",
    receipt: str = "",
    description: str = "",
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    column_filters: str = "",
) -> dict:
    query = await _master_query(
        request, **_common_filters(
            year, month, search, truck, category, receipt, description,
            date_from, date_to, column_filters,
        )
    )
    total = await _database(request).transactions.count_documents(query)
    return {"count": int(total)}


async def _compute_master_totals(db: Any, query: dict[str, Any]) -> dict[str, float]:
    result = await aggregate_list(
        db.transactions,
        [
            {"$match": query},
            {
                "$group": {
                    "_id": None,
                    "tzs_total": {
                        "$sum": {
                            "$cond": [
                                {
                                    "$in": [
                                        {"$toUpper": "$currency"},
                                        ["TZS", "TSH", "TZ"],
                                    ]
                                },
                                "$amount",
                                0,
                            ]
                        }
                    },
                    "usd_total": {
                        "$sum": {
                            "$cond": [
                                {"$eq": [{"$toUpper": "$currency"}, "USD"]},
                                "$amount",
                                0,
                            ]
                        }
                    },
                    # Same rule as daily Simple summaries (notes_flag rows).
                    "refund_total": {
                        "$sum": {
                            "$cond": [
                                {"$eq": ["$notes_flag", True]},
                                "$amount",
                                0,
                            ]
                        }
                    },
                }
            },
        ],
        1,
    )
    if result:
        return {
            "tzs": float(result[0].get("tzs_total") or 0),
            "usd": float(result[0].get("usd_total") or 0),
            "refund": float(result[0].get("refund_total") or 0),
        }
    return {"tzs": 0.0, "usd": 0.0, "refund": 0.0}


async def _compute_master_month_totals(db: Any, year: int) -> dict[str, Any]:
    start = datetime(year, 1, 1)
    end = datetime(year, 12, 31, 23, 59, 59)
    pipeline = [
        {
            "$match": {
                "verified": True,
                "deletion_requested": {"$ne": True},
                "trashed": {"$ne": True},
                **master_period_clause(start, end),
            }
        },
        {
            "$group": {
                "_id": {"$month": "$date"},
                "tzs": sum_amount_if_currency("TZS", "TSH", "TZ"),
                "usd": sum_amount_if_currency("USD"),
                "zmw": sum_amount_if_currency("ZMW", "ZMB", "ZK"),
                "count": {"$sum": 1},
            }
        },
    ]
    docs = await aggregate_list(db.transactions, pipeline, 12)
    months = {
        str(int(doc["_id"])): {
            "tzs": float(doc.get("tzs") or 0),
            "usd": float(doc.get("usd") or 0),
            "zmw": float(doc.get("zmw") or 0),
            "count": int(doc.get("count") or 0),
        }
        for doc in docs
        if doc.get("_id") is not None
    }
    return {"year": year, "months": months}


async def _master_meta_query(db: Any, year: int | None) -> dict[str, Any]:
    """Same row scope as the Master grid (no trashed / deletion-requested /
    supplier rows) so every toolbar option can actually match something."""
    start, end, _ = master_year_bounds(year, 0)
    return exclude_supplier_payments(
        master_base_match(start, end), await _supplier_names_lower(db)
    )


async def _compute_master_trucks(db: Any, year: int | None) -> list[str]:
    query = await _master_meta_query(db, year)
    vals = await db.transactions.distinct("truck_number", query)
    return sorted(v for v in vals if isinstance(v, str) and v.strip())


async def _compute_master_categories(db: Any, year: int | None) -> list[str]:
    query = await _master_meta_query(db, year)
    vals = await db.transactions.distinct("category_name", query)
    return sorted(
        (v for v in vals if isinstance(v, str) and v.strip()), key=str.lower
    )


@master.get("/totals")
async def master_totals(
    request: Request,
    _manager: Manager,
    year: int | None = Query(None, ge=2000, le=2100),
    month: int = Query(0, ge=0, le=12),
    search: str = "",
    truck: str = "",
    category: str = "",
    receipt: str = "",
    description: str = "",
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    column_filters: str = "",
) -> dict:
    query = await _master_query(
        request, **_common_filters(
            year, month, search, truck, category, receipt, description,
            date_from, date_to, column_filters,
        )
    )
    return await _compute_master_totals(_database(request), query)


@master.get("/month-totals")
async def master_month_totals(
    request: Request,
    _manager: Manager,
    year: int = Query(..., ge=2000, le=2100),
) -> dict:
    return await _compute_master_month_totals(_database(request), year)


@master.get("/years")
async def master_years(request: Request, _manager: Manager) -> dict:
    pipeline = [
        {
            "$match": {
                "verified": True,
                "deletion_requested": {"$ne": True},
                "trashed": {"$ne": True},
            }
        },
        {
            "$project": {
                "years": {
                    "$setUnion": [
                        {
                            "$cond": [
                                {"$ne": [{"$ifNull": ["$date", None]}, None]},
                                [{"$year": "$date"}],
                                [],
                            ]
                        },
                        {
                            "$cond": [
                                {
                                    "$ne": [
                                        {"$ifNull": ["$import_primary_date", None]},
                                        None,
                                    ]
                                },
                                [{"$year": "$import_primary_date"}],
                                [],
                            ]
                        },
                    ]
                }
            }
        },
        {"$unwind": "$years"},
        {"$group": {"_id": "$years"}},
        {"$sort": {"_id": -1}},
    ]
    docs = await aggregate_list(_database(request).transactions, pipeline, 50)
    years = [int(d["_id"]) for d in docs if d.get("_id") is not None]
    if not years:
        y = date.today().year
        return {"items": [y - 1, y, y + 1]}
    lo = min(years) - 1
    hi = max(max(years), date.today().year) + 1
    return {"items": list(range(hi, lo - 1, -1))}


@master.get("/meta/trucks")
async def master_trucks(
    request: Request,
    _manager: Manager,
    year: int | None = Query(None, ge=2000, le=2100),
) -> dict:
    return {"items": await _compute_master_trucks(_database(request), year)}


@master.get("/meta/categories")
async def master_categories(
    request: Request,
    _manager: Manager,
    year: int | None = Query(None, ge=2000, le=2100),
) -> dict:
    return {"items": await _compute_master_categories(_database(request), year)}


@master.get("/meta/bootstrap")
async def master_bootstrap(
    request: Request,
    _manager: Manager,
    year: int | None = Query(None, ge=2000, le=2100),
    month: int = Query(0, ge=0, le=12),
    search: str = "",
    truck: str = "",
    category: str = "",
    receipt: str = "",
    description: str = "",
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    column_filters: str = "",
    include_year_meta: bool = Query(
        True,
        description="When true, also return month_totals / trucks / categories",
    ),
) -> dict:
    """Composite Master background payload (one RTT for footer + filter meta)."""
    db = _database(request)
    query = await _master_query(
        request,
        **_common_filters(
            year, month, search, truck, category, receipt, description,
            date_from, date_to, column_filters,
        ),
    )
    meta_year = year or date.today().year
    if include_year_meta:
        totals, month_payload, trucks, categories = await asyncio.gather(
            _compute_master_totals(db, query),
            _compute_master_month_totals(db, meta_year),
            _compute_master_trucks(db, meta_year),
            _compute_master_categories(db, meta_year),
        )
        return {
            "totals": totals,
            "month_totals": month_payload.get("months") or {},
            "trucks": trucks,
            "categories": categories,
        }
    totals = await _compute_master_totals(db, query)
    return {
        "totals": totals,
        "month_totals": None,
        "trucks": None,
        "categories": None,
    }


@master.get("/meta/column-values")
async def master_column_values(
    request: Request,
    _manager: Manager,
    field: str = Query(..., min_length=1),
    year: int | None = Query(None, ge=2000, le=2100),
    month: int = Query(0, ge=0, le=12),
    search: str = "",
    truck: str = "",
    category: str = "",
    receipt: str = "",
    description: str = "",
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    column_filters: str = "",
) -> dict:
    if field not in MASTER_COL_FIELDS:
        raise ApiError(422, "invalid_field", f"Unknown column field '{field}'")

    filters = parse_column_filters_json(column_filters)
    filters = {
        k: v for k, v in filters.items() if k != field and k in MASTER_COL_FIELDS
    }
    column_filters_raw = json.dumps(filters) if filters else ""
    query = await _master_query(
        request,
        **_common_filters(
            year,
            month,
            search,
            truck,
            category,
            receipt,
            description,
            date_from,
            date_to,
            column_filters_raw,
        ),
    )
    db = _database(request)
    _year = year or date.today().year

    if field == "date":
        vals = await db.transactions.distinct("date", query)
        out: set[str] = set()
        for v in vals:
            if v is None:
                continue
            try:
                if isinstance(v, datetime):
                    out.add(v.strftime("%d %b"))
                elif isinstance(v, date):
                    out.add(v.strftime("%d %b"))
            except Exception:
                continue
        items = sorted(
            out,
            key=lambda s: (parse_master_filter_date(s, _year) or datetime.max, s),
        )
        return {"items": items}

    if field == "item":
        # ITEM cell = item, falling back to category_name when item is empty.
        docs = await aggregate_list(
            db.transactions,
            [
                {"$match": query},
                {
                    "$group": {
                        "_id": {
                            "$cond": [
                                {"$in": [{"$ifNull": ["$item", ""]}, [""]]},
                                "$category_name",
                                "$item",
                            ]
                        }
                    }
                },
            ],
            None,
        )
        names = {d["_id"] for d in docs if isinstance(d.get("_id"), str) and d["_id"]}
        return {"items": sorted(names, key=str.lower)}

    if field == "receipt_status":
        raw = await db.transactions.distinct("receipt_status", query)
        labels = {master_receipt_label(st) for st in raw}
        if await db.transactions.count_documents(
            merge_and_clauses(dict(query), [{"receipt_status": None}]), limit=1
        ):
            labels.add("Pending")
        return {"items": sorted(labels)}

    if field in ("tzs", "usd"):
        # Group on the inputs of the grid's amount cells, then format with the
        # exact same rules so every ▾ label round-trips to the filter.
        docs = await aggregate_list(
            db.transactions,
            [
                {"$match": query},
                {
                    "$group": {
                        "_id": {
                            "c": "$currency",
                            "a": "$amount",
                            "u": "$amount_usd",
                        }
                    }
                },
            ],
            None,
        )
        pick = 0 if field == "tzs" else 1
        amounts: set[str] = set()
        for d in docs:
            key = d.get("_id") or {}
            label = master_amount_labels(key.get("c"), key.get("a"), key.get("u"))[pick]
            if label:
                amounts.add(label)

        def _amount_sort(s: str) -> tuple:
            parts = s.split()
            return (len(parts) > 1, parse_master_filter_amount(parts[-1]) or 0.0, s)

        return {"items": sorted(amounts, key=_amount_sort)}

    if field == "ref_float":
        vals = await db.transactions.distinct("ref_float", query)
        out_refs = {(v or "").strip().upper() for v in vals if (v or "").strip()}
        legacy_q = merge_and_clauses(
            dict(query),
            [
                {"notes_flag": True},
                {
                    "$or": [
                        {"ref_float": {"$exists": False}},
                        {"ref_float": ""},
                        {"ref_float": None},
                    ]
                },
            ],
        )
        if await db.transactions.count_documents(legacy_q, limit=1):
            out_refs.add("REFUND TO FLOAT")
        return {"items": sorted(out_refs, key=str.lower)}

    if field == "cashier":
        ids = await db.transactions.distinct("cashier_id", query)
        oids = [oid for oid in (_normalize_user_id(i) for i in ids) if oid is not None]
        names = await _cashier_names_map(db, oids) if oids else {}
        labels = {master_short_name(n) for n in names.values() if n}
        return {"items": sorted(labels, key=str.lower)}

    db_field = {
        "description": "description",
        "truck_number": "truck_number",
        "memo": "memo",
        "ownership": "ownership",
        "approver": "approver",
    }.get(field)
    if not db_field:
        return {"items": []}
    vals = await db.transactions.distinct(db_field, query)
    return {"items": sorted((v for v in vals if v), key=str.lower)}


def _valid_id(value: str) -> ObjectId:
    try:
        return object_id(value)
    except ValueError:
        raise ApiError(422, "invalid_id", "Resource id is invalid") from None


def _actor_oid(user: dict[str, Any]) -> ObjectId:
    value = user.get("_id")
    if isinstance(value, ObjectId):
        return value
    try:
        return object_id(str(value))
    except ValueError:
        raise ApiError(500, "invalid_actor", "Authenticated user id is invalid") from None


async def _audit(
    request: Request,
    *,
    action: str,
    actor: dict[str, Any],
    entity_ids: list[ObjectId],
    details: dict[str, Any] | None = None,
) -> None:
    try:
        await _database(request).operation_events.insert_one(
            {
                "ts": utcnow(),
                "action": action,
                "actor_id": str(actor.get("_id") or ""),
                "actor_username": actor.get("username"),
                "actor_role": actor.get("role"),
                "entity_type": "transaction",
                "entity_ids": [str(oid) for oid in entity_ids],
                "outcome": "ok",
                "error": None,
                "request_id": getattr(request.state, "request_id", None)
                or uuid.uuid4().hex,
                "client": "api",
                "details": details or {},
            }
        )
    except Exception:
        pass


@master.post("/bulk-update")
async def bulk_update_master(
    body: BulkMasterUpdateRequest, request: Request, manager: Manager
) -> dict:
    ids = [_valid_id(str(raw).strip()) for raw in body.ids if str(raw).strip()]
    if not ids:
        return {"updated": 0}
    prepared = prepare_master_updates(dict(body.updates or {}))
    if not prepared:
        return {"updated": 0}
    prepared["last_edited_at"] = utcnow().replace(tzinfo=None)
    prepared["last_edited_by"] = _actor_oid(manager)
    result = await _database(request).transactions.update_many(
        {"_id": {"$in": ids}, **MASTER_EDIT_FILTER},
        {"$set": prepared},
    )
    n = int(result.matched_count)
    if n:
        await _audit(
            request,
            action="txn.master_update_bulk",
            actor=manager,
            entity_ids=ids,
            details={
                "count": n,
                "fields": sorted(str(k) for k in prepared.keys()),
            },
        )
        await _schedule_master_receipt_effects(
            request, ids, set(prepared.keys())
        )
    return {"updated": n}


@master.post("/bulk-patch")
async def bulk_patch_master(
    body: BulkMasterPatchRequest, request: Request, manager: Manager
) -> dict:
    """Apply heterogeneous dirty-row edits in one ``bulk_write`` + one audit."""
    actor_oid = _actor_oid(manager)
    edited_at = utcnow().replace(tzinfo=None)
    ops: list[UpdateOne] = []
    ids: list[ObjectId] = []
    touched_fields: set[str] = set()
    for item in body.items:
        oid = _valid_id(str(item.id).strip())
        prepared = prepare_master_updates(dict(item.updates or {}))
        if not prepared:
            continue
        touched_fields.update(str(k) for k in prepared.keys())
        prepared["last_edited_at"] = edited_at
        prepared["last_edited_by"] = actor_oid
        ops.append(
            UpdateOne(
                {"_id": oid, **MASTER_EDIT_FILTER},
                {"$set": prepared},
            )
        )
        ids.append(oid)
    if not ops:
        return {
            "updated": 0,
            "matched": 0,
            "requested": len(body.items),
        }

    result = await _database(request).transactions.bulk_write(ops, ordered=False)
    updated = int(getattr(result, "modified_count", 0) or 0)
    matched = int(getattr(result, "matched_count", 0) or 0)
    if matched:
        await _audit(
            request,
            action="txn.master_update_bulk_patch",
            actor=manager,
            entity_ids=ids[:40],
            details={
                "updated": updated,
                "matched": matched,
                "requested": len(body.items),
            },
        )
        await _schedule_master_receipt_effects(request, ids, touched_fields)
    return {
        "updated": updated,
        "matched": matched,
        "requested": len(body.items),
    }


@master.patch("/{tx_id}")
async def update_master(
    tx_id: str, body: MasterPatchRequest, request: Request, manager: Manager
) -> dict:
    oid = _valid_id(tx_id)
    prepared = prepare_master_updates(dict(body.updates or {}))
    if not prepared:
        return {"ok": False}
    prepared["last_edited_at"] = utcnow().replace(tzinfo=None)
    prepared["last_edited_by"] = _actor_oid(manager)
    result = await _database(request).transactions.update_one(
        {"_id": oid, **MASTER_EDIT_FILTER},
        {"$set": prepared},
    )
    ok = result.matched_count == 1
    if ok:
        await _audit(
            request,
            action="txn.master_update",
            actor=manager,
            entity_ids=[oid],
            details={"fields": sorted(str(k) for k in prepared.keys())},
        )
        await _schedule_master_receipt_effects(
            request, [oid], set(prepared.keys())
        )
    return {"ok": ok}
