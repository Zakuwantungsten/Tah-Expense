"""Paperwork → Records: company paper folders + upload (no expense row required).

Files stay in the shared ``receipt_files`` ledger with a ``record`` block and a
browse copy under ``records/<kind>/<slug>/YYYY/MM/``. Custom folders live in
``receipt_record_folders`` and are reused across uploads.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import tempfile
import uuid
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from bson import ObjectId

from .attachment_ops import attachments_root, display_name, safe_name, unique_name
from .mongo_async import aggregate_list
from .receipt_ops import (
    INBOX_APPROVED,
    ensure_receipt_workspace,
    quarantine_rejected_upload,
    resolve_receipt_file_path,
)
from .receipt_upload_security import UploadSecurityError, validate_receipt_upload
from .security import utcnow

# Page size for pack builders (not a hard export ceiling — callers batch).
_PACK_PAGE_SIZE = 500

# Already-compressed (or container) formats — STORE is far faster than DEFLATE
# and usually the same size (IDM/torrent-style: don't recompress payload bytes).
_ZIP_STORE_SUFFIXES = frozenset(
    {
        ".pdf",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".tif",
        ".tiff",
        ".heic",
        ".heif",
        ".zip",
        ".docx",
        ".xlsx",
        ".pptx",
        ".odt",
        ".ods",
        ".mp4",
        ".mov",
        ".avi",
    }
)

UTC = timezone.utc

RECORD_KINDS = frozenset({"item", "supplier", "separate", "custom"})
KIND_DISK = {
    "item": "items",
    "supplier": "suppliers",
    "separate": "separate",
    "custom": "custom",
}

# Sidebar Separate Expenses keys (accountant). Labels for destination pickers.
SEPARATE_RECORD_DESTINATIONS: tuple[tuple[str, str], ...] = (
    ("toll_plaza", "Toll Plaza"),
    ("parking_congo", "Parking Congo"),
    ("congo_exp", "Congo Expenses"),
    ("ahmed_kimvi", "Ahmed Kimvi (Klesa)"),
    ("zambia_parking", "Zambia Parking"),
    ("afritrack", "Afritrack"),
    ("third_party", "Third Party Covers"),
    ("comesa", "COMESA Covers"),
    ("sm_burhani", "SM Burhani"),
    ("rahntech", "RahnTech"),
)

# How an upload is grouped inside its destination folder on disk / in browse:
#   day   → …/<folder>/YYYY/MM/DD/<file>
#   month → …/<folder>/YYYY/MM/<file>   (default; legacy rows have no field)
#   year  → …/<folder>/YYYY/<file>
#   flat  → …/<folder>/<file>           (no date sub-folders)
# Chosen per upload; a folder remembers the last mode used. Changing the mode
# never relocates files that are already filed.
RECORD_GROUPINGS: tuple[str, ...] = ("day", "month", "year", "flat")
DEFAULT_RECORD_GROUPING = "month"


def normalize_record_grouping(value: Any, *, strict: bool = False) -> str:
    """``day`` / ``month`` / ``year`` / ``flat``; blank → default month."""
    key = str(value or "").strip().lower()
    if not key:
        return DEFAULT_RECORD_GROUPING
    if key not in RECORD_GROUPINGS:
        if strict:
            raise ValueError("grouping must be day, month, year, or flat")
        return DEFAULT_RECORD_GROUPING
    return key


def record_grouping_of(doc_or_record: dict[str, Any] | None) -> str:
    """Effective grouping of a stored file doc (or its ``record`` block)."""
    src = doc_or_record or {}
    rec = src.get("record") if isinstance(src.get("record"), dict) else src
    return normalize_record_grouping((rec or {}).get("grouping"))


def _parse_grouping_filter(value: str | list[str] | None) -> list[str]:
    """``"month,day"`` → ``["month", "day"]`` (validated, de-duplicated)."""
    if value is None:
        return []
    raw = value if isinstance(value, list) else str(value).split(",")
    out: list[str] = []
    for part in raw:
        key = str(part or "").strip().lower()
        if not key:
            continue
        if key not in RECORD_GROUPINGS:
            raise ValueError("grouping must be day, month, year, or flat")
        if key not in out:
            out.append(key)
    return out


def _grouping_mongo_clause(groupings: list[str]) -> dict[str, Any]:
    values: list[Any] = list(groupings)
    if DEFAULT_RECORD_GROUPING in groupings:
        # Legacy rows predate the field → they are month-grouped.
        values.extend([None, ""])
    return {"record.grouping": {"$in": values}}


def record_grouping_key(destination: dict[str, Any]) -> str:
    """Stable key of a destination folder for its remembered grouping."""
    kind = str(destination.get("kind") or "").strip().lower()
    if kind == "custom":
        return f"custom:{str(destination.get('folder_id') or destination.get('id') or '').strip()}"
    return f"{kind}:{' '.join(str(destination.get('ref_key') or '').split())}"


async def remember_record_grouping(
    db: Any, destination: dict[str, Any], grouping: str
) -> None:
    """Store the folder's last-used grouping (pre-selected on the next upload)."""
    key = record_grouping_key(destination)
    if key.endswith(":"):
        return
    coll = getattr(db, "receipt_record_groupings", None)
    if coll is None:
        return
    await coll.update_one(
        {"_id": key},
        {"$set": {"grouping": normalize_record_grouping(grouping), "updated_at": utcnow()}},
        upsert=True,
    )


async def list_record_groupings(db: Any) -> dict[str, str]:
    """``{"item:Diesel": "year", "custom:<id>": "flat", …}``."""
    coll = getattr(db, "receipt_record_groupings", None)
    if coll is None:
        return {}
    try:
        rows = await coll.find({}, {"grouping": 1}).to_list(length=None)
    except Exception:
        return {}
    return {
        str(r.get("_id")): normalize_record_grouping(r.get("grouping"))
        for r in rows
        if r.get("_id")
    }


_SLUG_RE = re.compile(r"[^a-z0-9]+")

# Custom folder limits. Big imported trees (a whole receipts drive with
# hundreds of nested folders) must fit; Windows itself allows 255-char names.
MAX_FOLDER_DEPTH = 32
MAX_FOLDER_LABEL = 255
_HEX24 = re.compile(r"^[0-9a-f]{24}$", re.IGNORECASE)


def record_slug(value: str, *, fallback: str = "untitled") -> str:
    text = (value or "").strip().lower()
    text = _SLUG_RE.sub("-", text).strip("-")
    return (text[:80] or fallback)


def _folder_segment(value: str, *, fallback: str = "unclassified") -> str:
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", (value or "").strip())
    text = text.strip(" .") or fallback
    return text[:80]


def records_root(base: Path) -> Path:
    return attachments_root(base) / "records"


def ensure_records_workspace(base: Path) -> dict[str, Path]:
    """Ensure receipt workspace plus ``records/`` kind roots."""
    workspace = ensure_receipt_workspace(base)
    root = records_root(base)
    paths = {
        **workspace,
        "records": root,
        "records_items": root / "items",
        "records_suppliers": root / "suppliers",
        "records_separate": root / "separate",
        "records_custom": root / "custom",
    }
    for path in paths.values():
        path.mkdir(parents=True, exist_ok=True)
    return paths


def _as_day_start(value: date | datetime | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
    return datetime(value.year, value.month, value.day, tzinfo=UTC)


def _as_day_end(value: date | datetime | None) -> datetime | None:
    start = _as_day_start(value)
    if start is None:
        return None
    return start.replace(hour=23, minute=59, second=59, microsecond=999999)


def parse_record_file_date(value: date | datetime | str | None) -> date:
    """Normalize optional filing date (backlog month/day). Defaults to today UTC."""
    if value is None or value == "":
        return utcnow().date()
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC).date()
        return value.astimezone(UTC).date()
    if isinstance(value, date):
        return value
    text = str(value).strip()[:10]
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError("file_date must be YYYY-MM-DD") from exc


def _parent_id_str(doc: dict[str, Any] | None) -> str | None:
    if not doc:
        return None
    raw = doc.get("parent_id")
    if raw in (None, ""):
        return None
    return str(raw)


def _serialize_folder(
    doc: dict[str, Any],
    *,
    path_labels: list[str] | None = None,
    path_slugs: list[str] | None = None,
    depth: int | None = None,
) -> dict[str, Any]:
    labels = list(path_labels or [])
    slugs = list(path_slugs or [])
    label = str(doc.get("label") or "")
    slug = str(doc.get("slug") or "")
    if not labels and label:
        labels = [label]
    if not slugs and slug:
        slugs = [slug]
    display = " / ".join(labels) if labels else label
    return {
        "id": str(doc.get("_id")),
        "kind": doc.get("kind") or "custom",
        "label": label,
        "slug": slug,
        "ref_key": doc.get("ref_key") or slug,
        "parent_id": _parent_id_str(doc),
        "path_labels": labels,
        "path_slugs": slugs,
        "display_label": display,
        "depth": int(depth if depth is not None else max(0, len(labels) - 1)),
        "created_at": doc.get("created_at"),
        "updated_at": doc.get("updated_at"),
        "created_by": str(doc["created_by"])
        if doc.get("created_by") is not None
        else None,
    }


async def _folder_ancestry(db: Any, doc: dict[str, Any]) -> list[dict[str, Any]]:
    """Root → leaf chain for a custom folder (up to ``MAX_FOLDER_DEPTH``)."""
    chain = [doc]
    seen = {doc.get("_id")}
    parent_raw = doc.get("parent_id")
    for _ in range(MAX_FOLDER_DEPTH):
        if parent_raw in (None, ""):
            break
        try:
            oid = parent_raw if isinstance(parent_raw, ObjectId) else ObjectId(str(parent_raw))
        except Exception:
            break
        if oid in seen:
            break
        parent = await db.receipt_record_folders.find_one(
            {"_id": oid, "kind": "custom", "deleted_at": None}
        )
        if not parent:
            break
        chain.insert(0, parent)
        seen.add(oid)
        parent_raw = parent.get("parent_id")
    return chain


async def _serialize_folder_with_path(db: Any, doc: dict[str, Any]) -> dict[str, Any]:
    chain = await _folder_ancestry(db, doc)
    labels = [str(d.get("label") or "").strip() or "Folder" for d in chain]
    slugs = [
        str(d.get("slug") or record_slug(str(d.get("label") or "folder"))) for d in chain
    ]
    return _serialize_folder(
        doc, path_labels=labels, path_slugs=slugs, depth=max(0, len(chain) - 1)
    )


def _split_folder_path(label: str) -> list[str]:
    """Split ``Parent/Child`` or ``Parent / Child`` into segments."""
    text = (label or "").replace("\\", "/")
    parts = [ " ".join(p.split()) for p in text.split("/") ]
    return [p for p in parts if p]


async def list_custom_folders(db: Any, *, include_deleted: bool = False) -> list[dict[str, Any]]:
    query: dict[str, Any] = {"kind": "custom"}
    if not include_deleted:
        query["deleted_at"] = None
    cursor = db.receipt_record_folders.find(query).sort([("label", 1)])
    docs = await cursor.to_list(length=None)
    rows = [await _serialize_folder_with_path(db, doc) for doc in docs]
    # Depth-first: parents before children, stable by display path
    rows.sort(
        key=lambda r: (
            "/".join(str(s).lower() for s in (r.get("path_slugs") or [r.get("slug") or ""])),
            str(r.get("label") or "").lower(),
        )
    )
    return rows


async def create_custom_folder(
    db: Any,
    *,
    label: str,
    actor_id: ObjectId | None = None,
    parent_id: str | ObjectId | None = None,
) -> dict[str, Any]:
    clean = " ".join((label or "").split())
    if not clean:
        raise ValueError("Folder label is required")
    if len(clean) > MAX_FOLDER_LABEL:
        raise ValueError("Folder label is too long")
    if "/" in clean or "\\" in clean:
        raise ValueError(
            "Folder name cannot contain /. Use Parent/Child to create a nested path."
        )

    parent_oid: ObjectId | None = None
    parent_doc: dict[str, Any] | None = None
    if parent_id not in (None, ""):
        try:
            parent_oid = (
                parent_id if isinstance(parent_id, ObjectId) else ObjectId(str(parent_id))
            )
        except Exception as exc:
            raise ValueError("Invalid parent folder id") from exc
        parent_doc = await db.receipt_record_folders.find_one(
            {"_id": parent_oid, "kind": "custom", "deleted_at": None}
        )
        if not parent_doc:
            raise ValueError("Parent custom folder not found")
        ancestry = await _folder_ancestry(db, parent_doc)
        if len(ancestry) >= MAX_FOLDER_DEPTH:
            raise ValueError(
                f"Custom folder nesting is limited to {MAX_FOLDER_DEPTH} levels"
            )

    slug = record_slug(clean)
    clash_query: dict[str, Any] = {
        "kind": "custom",
        "slug": slug,
        "deleted_at": None,
    }
    if parent_oid is None:
        clash_query["$or"] = [
            {"parent_id": None},
            {"parent_id": {"$exists": False}},
            {"parent_id": ""},
        ]
    else:
        clash_query["parent_id"] = parent_oid
    existing = await db.receipt_record_folders.find_one(clash_query)
    if existing:
        raise ValueError(
            f"A custom folder named “{existing.get('label') or clean}” already exists here"
        )
    now = utcnow()
    doc = {
        "kind": "custom",
        "label": clean,
        "slug": slug,
        "ref_key": slug,
        "parent_id": parent_oid,
        "created_at": now,
        "updated_at": now,
        "created_by": actor_id,
        "deleted_at": None,
    }
    result = await db.receipt_record_folders.insert_one(doc)
    doc["_id"] = result.inserted_id
    return await _serialize_folder_with_path(db, doc)


async def ensure_custom_folder_path(
    db: Any,
    *,
    path: str,
    actor_id: ObjectId | None = None,
) -> dict[str, Any]:
    """Create or reuse a nested custom folder from ``Parent/Child`` path text."""
    segments = _split_folder_path(path)
    if not segments:
        raise ValueError("Folder path is required")
    if len(segments) > MAX_FOLDER_DEPTH:
        raise ValueError(
            f"Custom folder nesting is limited to {MAX_FOLDER_DEPTH} levels"
        )
    parent_id: ObjectId | None = None
    current: dict[str, Any] | None = None
    for segment in segments:
        slug = record_slug(segment)
        query: dict[str, Any] = {
            "kind": "custom",
            "slug": slug,
            "deleted_at": None,
        }
        if parent_id is None:
            query["$or"] = [
                {"parent_id": None},
                {"parent_id": {"$exists": False}},
                {"parent_id": ""},
            ]
        else:
            query["parent_id"] = parent_id
        found = await db.receipt_record_folders.find_one(query)
        if found:
            current = found
            parent_id = found["_id"]
            continue
        created = await create_custom_folder(
            db, label=segment, actor_id=actor_id, parent_id=parent_id
        )
        parent_id = ObjectId(created["id"])
        current = await db.receipt_record_folders.find_one({"_id": parent_id})
    if not current:
        raise ValueError("Could not resolve custom folder path")
    return await _serialize_folder_with_path(db, current)


async def rename_custom_folder(
    db: Any,
    folder_id: ObjectId,
    *,
    label: str,
) -> dict[str, Any]:
    clean = " ".join((label or "").split())
    if not clean:
        raise ValueError("Folder label is required")
    if len(clean) > MAX_FOLDER_LABEL:
        raise ValueError("Folder label is too long")
    if "/" in clean or "\\" in clean:
        raise ValueError("Folder name cannot contain /")
    doc = await db.receipt_record_folders.find_one(
        {"_id": folder_id, "kind": "custom", "deleted_at": None}
    )
    if not doc:
        raise ValueError("Custom folder not found")
    new_slug = record_slug(clean)
    parent_raw = doc.get("parent_id")
    clash_query: dict[str, Any] = {
        "kind": "custom",
        "slug": new_slug,
        "deleted_at": None,
        "_id": {"$ne": folder_id},
    }
    if parent_raw in (None, ""):
        clash_query["$or"] = [
            {"parent_id": None},
            {"parent_id": {"$exists": False}},
            {"parent_id": ""},
        ]
    else:
        clash_query["parent_id"] = parent_raw
    clash = await db.receipt_record_folders.find_one(clash_query)
    if clash:
        raise ValueError(f"A custom folder named “{clash.get('label') or clean}” already exists here")
    await db.receipt_record_folders.update_one(
        {"_id": folder_id},
        {
            "$set": {
                "label": clean,
                "slug": new_slug,
                "ref_key": new_slug,
                "updated_at": utcnow(),
            }
        },
    )
    # Keep file metadata labels in sync; disk slug path stays as stored at upload
    # (browse copies are not relocated on rename in v1).
    await db.receipt_files.update_many(
        {"record.folder_id": str(folder_id)},
        {"$set": {"record.label": clean, "record.slug": new_slug, "record.ref_key": new_slug}},
    )
    updated = await db.receipt_record_folders.find_one({"_id": folder_id})
    return await _serialize_folder_with_path(db, updated or doc)


async def delete_custom_folder(
    db: Any,
    folder_id: ObjectId,
    *,
    cascade: bool = False,
    actor_id: ObjectId | None = None,
) -> dict[str, Any]:
    """Soft-delete a custom folder. With ``cascade``, trash filed files + subfolders."""
    doc = await db.receipt_record_folders.find_one(
        {"_id": folder_id, "kind": "custom", "deleted_at": None}
    )
    if not doc:
        raise ValueError("Custom folder not found")

    if not cascade:
        child = await db.receipt_record_folders.find_one(
            {"kind": "custom", "parent_id": folder_id, "deleted_at": None}
        )
        if child:
            raise ValueError(
                f"Cannot delete “{doc.get('label')}” — it still has subfolders. "
                "Delete or move children first, or use cascade trash."
            )
        in_use = await db.receipt_files.count_documents(
            {
                "record.folder_id": str(folder_id),
                "security_rejected": {"$ne": True},
                "trashed": {"$ne": True},
            }
        )
        if in_use:
            raise ValueError(
                f"Cannot delete “{doc.get('label')}” — {in_use} file(s) are filed there. "
                "Trash the files first, or use cascade trash."
            )
        now = utcnow()
        await db.receipt_record_folders.update_one(
            {"_id": folder_id},
            {"$set": {"deleted_at": now, "updated_at": now}},
        )
        return {
            "id": str(folder_id),
            "deleted": True,
            "cascade": False,
            "trashed_files": 0,
            "deleted_folders": 1,
        }

    # Cascade: collect this folder + all descendants, trash files, soft-delete folders.
    all_docs = await db.receipt_record_folders.find(
        {"kind": "custom", "deleted_at": None}
    ).to_list(length=None)
    by_parent: dict[str, list[dict[str, Any]]] = {}
    for row in all_docs:
        pid = str(row.get("parent_id") or "")
        by_parent.setdefault(pid, []).append(row)

    subtree: list[dict[str, Any]] = []

    def _walk(oid: ObjectId) -> None:
        key = str(oid)
        for child in by_parent.get(key, []):
            _walk(child["_id"])
        # Find self
        for row in all_docs:
            if row.get("_id") == oid:
                subtree.append(row)
                break

    _walk(folder_id)
    if not subtree:
        subtree = [doc]

    folder_ids = [str(r.get("_id")) for r in subtree if r.get("_id") is not None]
    file_docs = await db.receipt_files.find(
        {
            "record.folder_id": {"$in": folder_ids},
            "security_rejected": {"$ne": True},
            "trashed": {"$ne": True},
        },
        {"_id": 1},
    ).to_list(length=None)
    file_ids = [str(d.get("_id") or "") for d in file_docs if d.get("_id")]

    from .receipt_ops import trash_receipt_files

    trashed = await trash_receipt_files(db, file_ids=file_ids, actor_id=actor_id)
    now = utcnow()
    deleted_folders = 0
    for row in subtree:
        oid = row.get("_id")
        if oid is None:
            continue
        result = await db.receipt_record_folders.update_one(
            {"_id": oid, "deleted_at": None},
            {"$set": {"deleted_at": now, "updated_at": now}},
        )
        if int(getattr(result, "modified_count", 0) or 0) > 0:
            deleted_folders += 1

    return {
        "id": str(folder_id),
        "deleted": True,
        "cascade": True,
        "trashed_files": int(trashed.get("trashed") or 0),
        "deleted_folders": deleted_folders,
        # Sample for audit accountability (who cascade-trashed which files).
        "file_ids": file_ids[:40],
        "folder_ids": folder_ids[:40],
    }


# ── Trash: deleted folders as folders, restore brings folders back ─────────


async def _all_custom_folder_docs(db: Any) -> dict[str, dict[str, Any]]:
    docs = await db.receipt_record_folders.find({"kind": "custom"}).to_list(length=None)
    return {str(d.get("_id")): d for d in docs if d.get("_id") is not None}


def _folder_deleted(doc: dict[str, Any] | None) -> bool:
    return bool(doc) and doc.get("deleted_at") is not None


def _deleted_root_id(folders: dict[str, dict[str, Any]], folder_id: str) -> str | None:
    """Topmost deleted folder containing *folder_id* (itself included), else None."""
    cur = folders.get(str(folder_id or ""))
    if not _folder_deleted(cur):
        return None
    top = str(cur["_id"])
    for _ in range(12):
        parent = folders.get(str(cur.get("parent_id") or ""))
        if not _folder_deleted(parent):
            break
        top, cur = str(parent["_id"]), parent
    return top


def _folder_chain(folders: dict[str, dict[str, Any]], folder_id: str) -> list[dict[str, Any]]:
    """Root → leaf docs for *folder_id*, deleted or not."""
    chain: list[dict[str, Any]] = []
    cur = folders.get(str(folder_id or ""))
    seen: set[str] = set()
    while (
        cur is not None
        and str(cur["_id"]) not in seen
        and len(chain) <= MAX_FOLDER_DEPTH
    ):
        seen.add(str(cur["_id"]))
        chain.insert(0, cur)
        cur = folders.get(str(cur.get("parent_id") or ""))
    return chain


def _folder_subtree(folders: dict[str, dict[str, Any]], root_id: str) -> list[str]:
    children: dict[str, list[str]] = {}
    for fid, doc in folders.items():
        children.setdefault(str(doc.get("parent_id") or ""), []).append(fid)
    out: list[str] = []
    stack = [str(root_id)]
    while stack:
        cur = stack.pop()
        if cur in out:
            continue
        out.append(cur)
        stack.extend(children.get(cur) or [])
    return out


async def revive_record_folders(db: Any, folder_ids: set[str] | list[str]) -> dict[str, Any]:
    """Bring deleted custom folders (and their deleted ancestors) back.

    Restoring files from Trash only un-trashes the files; without this their
    ``record.folder_id`` would still point at a deleted folder and they would
    vanish from Records. If a live folder with the same name now exists in the
    same place (re-created after the delete), files and subfolders are joined
    into that folder instead of creating a duplicate.
    """
    folders = await _all_custom_folder_docs(db)
    wanted: list[str] = []
    for fid in folder_ids:
        for doc in _folder_chain(folders, str(fid)):
            key = str(doc["_id"])
            if _folder_deleted(doc) and key not in wanted:
                wanted.append(key)
    # Parents first so a child's clash check sees its revived parent.
    wanted.sort(key=lambda k: len(_folder_chain(folders, k)))
    revived = 0
    merged = 0
    now = utcnow()
    for key in wanted:
        doc = folders[key]
        clash = next(
            (
                other
                for other in folders.values()
                if not _folder_deleted(other)
                and str(other["_id"]) != key
                and str(other.get("slug") or "") == str(doc.get("slug") or "")
                and str(other.get("parent_id") or "") == str(doc.get("parent_id") or "")
            ),
            None,
        )
        if clash is not None:
            live_id = clash["_id"]
            await db.receipt_files.update_many(
                {"record.folder_id": key}, {"$set": {"record.folder_id": str(live_id)}}
            )
            await db.receipt_record_folders.update_many(
                {"parent_id": doc["_id"]}, {"$set": {"parent_id": live_id}}
            )
            for other in folders.values():
                if str(other.get("parent_id") or "") == key:
                    other["parent_id"] = live_id
            merged += 1
            continue
        await db.receipt_record_folders.update_one(
            {"_id": doc["_id"]}, {"$set": {"deleted_at": None, "updated_at": now}}
        )
        doc["deleted_at"] = None
        revived += 1
    return {"revived_folders": revived, "merged_folders": merged}


async def revive_folders_for_files(db: Any, file_ids: list[str]) -> dict[str, Any]:
    """After restoring *file_ids*, revive the custom folders they belong to."""
    ids = [str(x).strip() for x in file_ids if str(x or "").strip()]
    if not ids:
        return {"revived_folders": 0, "merged_folders": 0}
    docs = await db.receipt_files.find(
        {"_id": {"$in": ids}}, {"record.folder_id": 1}
    ).to_list(length=None)
    folder_ids = {
        str((d.get("record") or {}).get("folder_id") or "")
        for d in docs
        if (d.get("record") or {}).get("folder_id")
    }
    return await revive_record_folders(db, folder_ids)


async def heal_orphaned_record_files(db: Any) -> dict[str, Any]:
    """Live files whose custom folder is deleted → bring that folder back.

    Older APIs restored files from Trash without their folder, leaving them
    invisible in Records (they still showed in Receipt storage). A deleted
    folder that holds live files is never intended, so revive it. Cheap when
    healthy: one small query for deleted folder ids.
    """
    deleted = await db.receipt_record_folders.find(
        {"kind": "custom", "deleted_at": {"$ne": None}}, {"_id": 1}
    ).to_list(length=None)
    if not deleted:
        return {"revived_folders": 0, "merged_folders": 0}
    ids = [str(d["_id"]) for d in deleted if d.get("_id") is not None]
    live = await db.receipt_files.find(
        {
            "record.folder_id": {"$in": ids},
            "trashed": {"$ne": True},
            "security_rejected": {"$ne": True},
        },
        {"record.folder_id": 1},
    ).to_list(length=None)
    orphan = {
        str((d.get("record") or {}).get("folder_id") or "")
        for d in live
        if (d.get("record") or {}).get("folder_id")
    }
    if not orphan:
        return {"revived_folders": 0, "merged_folders": 0}
    return await revive_record_folders(db, orphan)


async def move_custom_folder(
    db: Any, base: Path, folder_id: ObjectId, *, parent_id: str | None
) -> dict[str, Any]:
    """Relocate a custom folder under another parent (``None`` = top level).

    Like moving a folder in Explorer: subfolders and files go with it, and
    every file's browse copy moves to the new ``records/custom/…`` path.
    """
    folders = await _all_custom_folder_docs(db)
    key = str(folder_id)
    doc = folders.get(key)
    if not doc or _folder_deleted(doc):
        raise ValueError("Custom folder not found")
    target = str(parent_id or "").strip() or None
    subtree = [f for f in _folder_subtree(folders, key) if not _folder_deleted(folders.get(f))]
    if target is not None:
        parent = folders.get(target)
        if not parent or _folder_deleted(parent):
            raise ValueError("Target folder not found")
        if target in subtree:
            raise ValueError("A folder cannot be moved into itself or its own subfolder")
    if str(doc.get("parent_id") or "") == str(target or ""):
        raise ValueError(f"“{doc.get('label')}” is already there")
    # Depth: target chain + this subtree's height must stay within the limit.
    height = max(
        len(_folder_chain(folders, f)) - len(_folder_chain(folders, key)) + 1 for f in subtree
    )
    base_depth = len(_folder_chain(folders, target)) if target else 0
    if base_depth + height > MAX_FOLDER_DEPTH:
        raise ValueError(
            f"Custom folder nesting is limited to {MAX_FOLDER_DEPTH} levels"
        )
    slug = str(doc.get("slug") or "")
    clash = next(
        (
            other
            for oid, other in folders.items()
            if oid != key
            and not _folder_deleted(other)
            and str(other.get("slug") or "") == slug
            and str(other.get("parent_id") or "") == str(target or "")
        ),
        None,
    )
    if clash is not None:
        raise ValueError(
            f"A folder named “{clash.get('label')}” already exists there — rename one first"
        )
    await db.receipt_record_folders.update_one(
        {"_id": folder_id},
        {"$set": {"parent_id": ObjectId(target) if target else None, "updated_at": utcnow()}},
    )
    moved_files = 0
    for fid in subtree:
        docs = await db.receipt_files.find(
            {"record.folder_id": fid, "trashed": {"$ne": True}}, {"_id": 1}
        ).to_list(length=None)
        ids = [str(d["_id"]) for d in docs if d.get("_id") is not None]
        if not ids:
            continue
        dest = await resolve_record_destination(db, kind="custom", folder_id=fid)
        result = await move_record_files(db, base, file_ids=ids, destination=dest)
        moved_files += int(result.get("moved") or 0)
    updated = await db.receipt_record_folders.find_one({"_id": folder_id})
    return {**(await _serialize_folder_with_path(db, updated or doc)), "moved_files": moved_files}


_TRASH_FIELDS = {
    "original_filename": 1,
    "size": 1,
    "content_type": 1,
    "inbox_status": 1,
    "stored_path": 1,
    "trash_origin": 1,
    "source": 1,
    "trashed_at": 1,
    "uploaded_at": 1,
    "record": 1,
}


def _loose(text: str) -> str:
    return "".join(ch for ch in str(text or "").casefold() if ch.isalnum())


async def list_trash_view(
    db: Any, *, q: str = "", folder_id: str = "", limit: int = 2000
) -> dict[str, Any]:
    """Trash like the Windows Recycle Bin: a deleted folder is ONE row.

    Without *folder_id*: ``folders`` = deleted custom folders (topmost only)
    with their trashed file count / size, ``items`` = trashed files that are
    not inside a deleted folder. With *folder_id*: ``items`` = every trashed
    file inside that deleted folder (and its subfolders).
    """
    from .receipt_ops import _trash_item_type

    folders = await _all_custom_folder_docs(db)
    docs = (
        await db.receipt_files.find({"trashed": True}, _TRASH_FIELDS)
        .sort([("trashed_at", -1), ("uploaded_at", -1)])
        .to_list(length=None)
    )
    total = len(docs)
    needle = _loose(q)
    want_root = str(folder_id or "").strip()
    groups: dict[str, dict[str, Any]] = {}
    items: list[dict[str, Any]] = []
    for doc in docs:
        rec = doc.get("record") if isinstance(doc.get("record"), dict) else {}
        root = _deleted_root_id(folders, str(rec.get("folder_id") or ""))
        name = str(doc.get("original_filename") or "")
        if want_root:
            if root != want_root:
                continue
        elif root is not None:
            g = groups.setdefault(
                root, {"file_count": 0, "total_size": 0, "trashed_at": None}
            )
            g["file_count"] += 1
            g["total_size"] += int(doc.get("size") or 0)
            when = doc.get("trashed_at")
            if when is not None and (g["trashed_at"] is None or when > g["trashed_at"]):
                g["trashed_at"] = when
            continue
        if needle and needle not in _loose(name):
            continue
        origin = str(doc.get("trash_origin") or rec.get("path") or doc.get("stored_path") or "")
        chain = _folder_chain(folders, str(rec.get("folder_id") or ""))
        items.append(
            {
                "id": str(doc.get("_id") or ""),
                "original_filename": name,
                "size": int(doc.get("size") or 0),
                "content_type": doc.get("content_type") or "",
                "item_type": _trash_item_type(doc),
                "inbox_status": doc.get("inbox_status") or "",
                "stored_path": doc.get("stored_path") or "",
                "original_location": origin.replace("\\", "/"),
                "folder_path": " / ".join(str(d.get("label") or "") for d in chain),
                "file_date": rec.get("file_date") or None,
                "source": doc.get("source") or "",
                "trashed_at": doc.get("trashed_at"),
                "uploaded_at": doc.get("uploaded_at"),
                "record_kind": rec.get("kind") or "",
                "record_label": rec.get("label") or rec.get("ref_key") or "",
            }
        )
    folder_rows: list[dict[str, Any]] = []
    for root, stats in groups.items():
        chain = _folder_chain(folders, root)
        labels = [str(d.get("label") or "Folder") for d in chain]
        if needle and not any(needle in _loose(lab) for lab in labels):
            continue
        slugs = [str(d.get("slug") or record_slug(str(d.get("label") or ""))) for d in chain]
        folder_rows.append(
            {
                "folder_id": root,
                "label": labels[-1] if labels else "Folder",
                "display_label": " / ".join(labels),
                "original_location": "records/custom/" + "/".join(slugs),
                "subfolders": max(0, len(_folder_subtree(folders, root)) - 1),
                **stats,
            }
        )
    folder_rows.sort(key=lambda r: str(r.get("trashed_at") or ""), reverse=True)
    cap = max(1, min(int(limit), 10_000))
    return {
        "folders": folder_rows,
        "items": items[:cap],
        "total": total,
        "shown": min(len(items), cap),
    }


async def trashed_file_ids_in_folder(db: Any, folder_id: str) -> list[str]:
    """Every trashed file inside deleted folder *folder_id* (incl. subfolders)."""
    folders = await _all_custom_folder_docs(db)
    subtree = _folder_subtree(folders, str(folder_id))
    docs = await db.receipt_files.find(
        {"trashed": True, "record.folder_id": {"$in": subtree}}, {"_id": 1}
    ).to_list(length=None)
    return [str(d["_id"]) for d in docs if d.get("_id") is not None]


async def restore_trashed_folder(db: Any, folder_id: str) -> dict[str, Any]:
    """Restore a deleted folder: its subfolders come back and every file in it."""
    from .receipt_ops import restore_trashed_receipt_files

    folders = await _all_custom_folder_docs(db)
    root = str(folder_id or "").strip()
    if root not in folders:
        raise ValueError("Folder not found")
    subtree = _folder_subtree(folders, root)
    ids = await trashed_file_ids_in_folder(db, root)
    result = await restore_trashed_receipt_files(db, file_ids=ids)
    revive = await revive_record_folders(
        db, {fid for fid in subtree if _folder_deleted(folders.get(fid))}
    )
    return {**result, **revive, "folder_id": root}


async def _record_file_stats(
    db: Any,
) -> tuple[
    dict[tuple[str, str], dict[str, int]],
    dict[str, dict[str, int]],
]:
    """Counts + byte totals of Records files by (kind, ref_key) and custom folder_id."""
    pipeline = [
        {
            "$match": {
                "record": {"$exists": True, "$ne": None},
                "security_rejected": {"$ne": True},
                "trashed": {"$ne": True},
            }
        },
        {
            "$group": {
                "_id": {
                    "kind": "$record.kind",
                    "ref_key": "$record.ref_key",
                    "folder_id": "$record.folder_id",
                },
                "count": {"$sum": 1},
                "total_size": {"$sum": {"$ifNull": ["$size", 0]}},
            }
        },
    ]
    by_ref: dict[tuple[str, str], dict[str, int]] = {}
    by_folder: dict[str, dict[str, int]] = {}
    # PyMongo AsyncMongoClient: aggregate() is a coroutine (see mongo_async).
    rows = await aggregate_list(db.receipt_files, pipeline, length=None)
    for row in rows:
        key = row.get("_id") or {}
        kind = str(key.get("kind") or "").strip().lower()
        count = int(row.get("count") or 0)
        total_size = int(row.get("total_size") or 0)
        if count <= 0 or not kind:
            continue
        folder_id = key.get("folder_id")
        if folder_id not in (None, ""):
            fid = str(folder_id).strip()
            if fid:
                prev = by_folder.get(fid) or {"count": 0, "total_size": 0}
                prev["count"] += count
                prev["total_size"] += total_size
                by_folder[fid] = prev
        ref_key = " ".join(str(key.get("ref_key") or "").split())
        if ref_key:
            pair = (kind, ref_key)
            prev = by_ref.get(pair) or {"count": 0, "total_size": 0}
            prev["count"] += count
            prev["total_size"] += total_size
            by_ref[pair] = prev
    return by_ref, by_folder


async def _record_file_counts(
    db: Any,
) -> tuple[dict[tuple[str, str], int], dict[str, int]]:
    """Counts of indexed Records files by (kind, ref_key) and by custom folder_id."""
    by_ref_stats, by_folder_stats = await _record_file_stats(db)
    by_ref = {k: int(v.get("count") or 0) for k, v in by_ref_stats.items()}
    by_folder = {k: int(v.get("count") or 0) for k, v in by_folder_stats.items()}
    return by_ref, by_folder


async def list_record_destinations(db: Any) -> dict[str, Any]:
    """Picker payload: items, suppliers, separate feeds, custom folders.

    Each row includes ``file_count`` and ``total_size`` (bytes of indexed Records
    files for that destination).
    """
    try:
        await heal_orphaned_record_files(db)
    except Exception:  # never block the picker on a repair attempt
        pass
    by_ref, by_folder = await _record_file_stats(db)
    cats = await db.categories.find(
        {},
        {"name": 1, "sidebar_name": 1, "is_supplier": 1},
    ).sort([("name", 1)]).to_list(length=2000)

    items: list[dict[str, Any]] = []
    suppliers: list[dict[str, Any]] = []
    for cat in cats:
        name = str(cat.get("name") or "").strip()
        if not name:
            continue
        label = str(cat.get("sidebar_name") or name).strip() or name
        kind = "supplier" if cat.get("is_supplier") is True else "item"
        stats = by_ref.get((kind, name)) or {}
        row = {
            "ref_key": name,
            "label": label,
            "slug": record_slug(name),
            "file_count": int(stats.get("count") or 0),
            "total_size": int(stats.get("total_size") or 0),
        }
        if kind == "supplier":
            suppliers.append(row)
        else:
            items.append(row)

    separate = []
    for key, label in SEPARATE_RECORD_DESTINATIONS:
        stats = by_ref.get(("separate", key)) or {}
        separate.append(
            {
                "ref_key": key,
                "label": label,
                "slug": record_slug(key),
                "file_count": int(stats.get("count") or 0),
                "total_size": int(stats.get("total_size") or 0),
            }
        )
    customs = await list_custom_folders(db)
    for row in customs:
        fid = str(row.get("id") or "").strip()
        stats = by_folder.get(fid) if fid else None
        row["file_count"] = int((stats or {}).get("count") or 0)
        row["total_size"] = int((stats or {}).get("total_size") or 0)
    return {
        "items": items,
        "suppliers": suppliers,
        "separate": separate,
        "custom": customs,
        # Last grouping each folder was uploaded with (absent = month).
        "groupings": await list_record_groupings(db),
        "default_grouping": DEFAULT_RECORD_GROUPING,
    }


async def discard_record_upload_batch(
    db: Any,
    base: Path,
    file_ids: list[str],
) -> int:
    """Hard-delete Records files from a failed / cancelled multi-upload batch.

    Unlike park discard, this intentionally removes ``inbox_status=approved``
    record filings (they are company paper, not chase inbox).
    """
    discarded = 0
    root = attachments_root(base)
    for raw in file_ids:
        fid = (raw or "").strip()
        if not fid:
            continue
        doc = await db.receipt_files.find_one({"_id": fid})
        if not doc:
            continue
        if not isinstance(doc.get("record"), dict):
            continue
        if doc.get("transaction_ids"):
            # Linked to an expense — never roll back via upload batch discard.
            continue
        paths: list[Path] = []
        primary = resolve_receipt_file_path(base, doc)
        if primary is not None:
            paths.append(primary)
        for rel in doc.get("materialized_paths") or []:
            text = str(rel or "").replace("\\", "/").lstrip("/")
            if not text:
                continue
            paths.append(root / Path(*text.split("/")))
        rec_path = str((doc.get("record") or {}).get("path") or "").replace("\\", "/")
        if rec_path:
            paths.append(root / Path(*rec_path.lstrip("/").split("/")))
        await db.receipt_files.delete_one({"_id": fid})
        seen: set[str] = set()
        for path in paths:
            try:
                key = str(path.resolve())
            except OSError:
                key = str(path)
            if key in seen:
                continue
            seen.add(key)
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        discarded += 1
    return discarded


async def resolve_record_destination(
    db: Any,
    *,
    kind: str,
    ref_key: str = "",
    folder_id: str = "",
) -> dict[str, Any]:
    """Normalize upload destination into kind/label/slug/folder_id/ref_key."""
    key = (kind or "").strip().lower()
    if key not in RECORD_KINDS:
        raise ValueError("kind must be item, supplier, separate, or custom")

    if key == "custom":
        fid_raw = (folder_id or "").strip()
        if not fid_raw:
            # Allow create-by-label via ref_key only when folder_id absent? No —
            # customs must be created first so reuse is explicit.
            raise ValueError("Custom destination requires folder_id")
        if not _HEX24.match(fid_raw):
            raise ValueError("Invalid custom folder id")
        try:
            oid = ObjectId(fid_raw)
        except Exception as exc:
            raise ValueError("Invalid custom folder id") from exc
        doc = await db.receipt_record_folders.find_one(
            {"_id": oid, "kind": "custom", "deleted_at": None}
        )
        if not doc:
            raise ValueError("Custom folder not found")
        serialized = await _serialize_folder_with_path(db, doc)
        return {
            "kind": "custom",
            "folder_id": serialized["id"],
            "ref_key": serialized.get("ref_key") or serialized.get("slug") or "",
            "label": serialized.get("display_label") or serialized.get("label") or "",
            "slug": serialized.get("slug") or record_slug(str(doc.get("label") or "custom")),
            "path_slugs": list(serialized.get("path_slugs") or []),
            "path_labels": list(serialized.get("path_labels") or []),
            "parent_id": serialized.get("parent_id"),
        }

    raw = " ".join((ref_key or "").split())
    if not raw:
        raise ValueError(f"{key} destination requires ref_key")

    if key == "separate":
        allowed = {k: lab for k, lab in SEPARATE_RECORD_DESTINATIONS}
        if raw not in allowed:
            # Accept label match too
            by_label = {lab.lower(): k for k, lab in SEPARATE_RECORD_DESTINATIONS}
            mapped = by_label.get(raw.lower())
            if not mapped:
                raise ValueError(f"Unknown separate expense key: {raw}")
            raw = mapped
        label = allowed[raw]
        return {
            "kind": "separate",
            "folder_id": None,
            "ref_key": raw,
            "label": label,
            "slug": record_slug(raw),
        }

    # item / supplier — match categories
    query: dict[str, Any] = {"name": raw}
    if key == "supplier":
        query["is_supplier"] = True
    else:
        query["is_supplier"] = {"$ne": True}
    cat = await db.categories.find_one(query)
    if not cat:
        # Case-insensitive fallback
        rx = {"$regex": f"^{re.escape(raw)}$", "$options": "i"}
        soft = {"name": rx}
        if key == "supplier":
            soft["is_supplier"] = True
        else:
            soft["is_supplier"] = {"$ne": True}
        cat = await db.categories.find_one(soft)
    if not cat:
        # Still allow filing under the typed key so accountants can file against
        # a label that is not (yet) in the catalog — Records is paper storage.
        label = raw
        name = raw
    else:
        name = str(cat.get("name") or raw).strip() or raw
        label = str(cat.get("sidebar_name") or name).strip() or name
    return {
        "kind": key,
        "folder_id": None,
        "ref_key": name,
        "label": label,
        "slug": record_slug(name),
    }


def _records_browse_rel(
    dest: dict[str, Any],
    *,
    stored_name: str,
    when: datetime | None = None,
    grouping: str = DEFAULT_RECORD_GROUPING,
) -> str:
    day = when or utcnow()
    if day.tzinfo is None:
        day = day.replace(tzinfo=UTC)
    else:
        day = day.astimezone(UTC)
    kind = dest["kind"]
    disk_kind = KIND_DISK[kind]
    path_slugs = [
        _folder_segment(str(s))
        for s in (dest.get("path_slugs") or [])
        if str(s or "").strip()
    ]
    if not path_slugs:
        path_slugs = [
            _folder_segment(dest.get("slug") or dest.get("ref_key") or "untitled")
        ]
    slug_path = "/".join(path_slugs)
    mode = normalize_record_grouping(grouping)
    year, month, dd = f"{day.year:04d}", f"{day.month:02d}", f"{day.day:02d}"
    period = {
        "day": f"{year}/{month}/{dd}/",
        "month": f"{year}/{month}/",
        "year": f"{year}/",
        "flat": "",
    }[mode]
    return (
        f"records/{disk_kind}/{slug_path}/{period}"
        f"{safe_name(Path(stored_name).name)}"
    )


def link_or_copy(src: Path, dest: Path) -> None:
    """Hard-link *dest* to *src* (same bytes, no extra disk); copy if not possible.

    Records' browse tree and ``files/`` live on one disk, so a link normally
    works. Deleting either name leaves the other intact.
    """
    try:
        if dest.exists() or dest.is_symlink():
            dest.unlink()
        os.link(src, dest)
    except OSError:
        shutil.copy2(src, dest)


def _write_record_bytes(
    content: bytes,
    *,
    staging: Path,
    dest_file: Path,
    browse_abs: Path,
    staged_path: Path | None,
) -> str:
    """Store the bytes (move the staged file when possible); return SHA-256."""
    checksum = hashlib.sha256(content).hexdigest()
    try:
        moved = False
        if staged_path is not None:
            try:
                if staged_path.stat().st_size == len(content):
                    os.replace(staged_path, dest_file)
                    moved = True
            except OSError:
                moved = False
        if not moved:
            staging.write_bytes(content)
            os.replace(staging, dest_file)
        browse_abs.parent.mkdir(parents=True, exist_ok=True)
        if browse_abs.resolve() != dest_file.resolve():
            link_or_copy(dest_file, browse_abs)
    except OSError:
        try:
            staging.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return checksum


async def store_record_file_bytes(
    db: Any,
    base: Path,
    *,
    filename: str,
    content: bytes,
    destination: dict[str, Any],
    actor_id: ObjectId | None = None,
    note: str = "",
    claimed_content_type: str | None = None,
    file_date: date | datetime | str | None = None,
    grouping: str = DEFAULT_RECORD_GROUPING,
    staged_path: Path | None = None,
) -> dict[str, Any]:
    """Validate, store under ``files/``, materialize under ``records/…``, index.

    ``file_date`` + ``grouping`` pick the browse folder (``YYYY/MM/DD``,
    ``YYYY/MM``, ``YYYY`` or none). ``uploaded_at`` remains the real upload
    timestamp; ``file_date`` is always kept as information.

    ``staged_path`` is the chunked-upload file holding *content*: when the
    bytes pass validation unchanged it is moved into ``files/`` (no second
    write). The ``records/…`` browse entry is a hard link to the same bytes,
    so a Records file takes its size on disk once, not twice.

    Validation, hashing and disk writes run in a worker thread so the API
    worker keeps serving other requests (chunks, other users) meanwhile.
    """
    mode = normalize_record_grouping(grouping, strict=True)
    ensure_records_workspace(base)
    try:
        checked = await asyncio.to_thread(
            validate_receipt_upload,
            filename,
            content,
            claimed_content_type=claimed_content_type,
        )
    except UploadSecurityError as exc:
        await quarantine_rejected_upload(
            db,
            base,
            filename=filename,
            content=content or b"",
            reason=str(exc),
            source="records",
            actor_id=actor_id,
            code=getattr(exc, "code", "upload_rejected"),
        )
        raise ValueError(str(exc)) from exc

    original_name = checked["filename"]
    # JPEG EXIF stripping returns new bytes; anything else is the very same
    # object, so the staged file on disk is exactly what gets stored.
    unchanged = checked["content"] is content
    content = checked["content"]
    content_type = checked["content_type"]

    file_id = uuid.uuid4().hex
    stored_name = f"{file_id}_{safe_name(original_name)}"
    relative = f"files/{stored_name}"
    workspace = ensure_records_workspace(base)
    staging = workspace["staging"] / f"record_{file_id}.part"
    dest_file = workspace["files"] / stored_name
    now = utcnow()
    filed_on = parse_record_file_date(file_date)
    filed_at = datetime(filed_on.year, filed_on.month, filed_on.day, tzinfo=UTC)
    browse_rel = _records_browse_rel(
        destination, stored_name=stored_name, when=filed_at, grouping=mode
    )
    browse_abs = attachments_root(base) / Path(*browse_rel.split("/"))

    checksum = await asyncio.to_thread(
        _write_record_bytes,
        content,
        staging=staging,
        dest_file=dest_file,
        browse_abs=browse_abs,
        staged_path=staged_path if unchanged else None,
    )

    note_clean = " ".join((note or "").split())[:500]
    path_slugs = [
        str(s) for s in (destination.get("path_slugs") or []) if str(s or "").strip()
    ]
    file_date_iso = filed_on.isoformat()
    record_block = {
        "kind": destination["kind"],
        "folder_id": destination.get("folder_id"),
        "ref_key": destination.get("ref_key") or "",
        "label": destination.get("label") or "",
        "slug": destination.get("slug") or "",
        "path_slugs": path_slugs,
        "path": browse_rel,
        "note": note_clean,
        "file_date": file_date_iso,
        "grouping": mode,
    }
    meta = {
        "id": file_id,
        "filename": original_name,
        "stored_name": relative,
        "stored_path": relative,
        "size": dest_file.stat().st_size,
        "sha256": checksum,
        "s3_key": "",
        "uploaded_at": now,
        "content_type": content_type,
        "record": record_block,
    }
    if actor_id is not None:
        meta["uploaded_by"] = actor_id

    doc = {
        "_id": file_id,
        "original_filename": original_name,
        "content_type": content_type,
        "size": meta["size"],
        "sha256": checksum,
        "stored_path": relative,
        "s3_key": "",
        "uploaded_at": now,
        "uploaded_by": actor_id,
        "source": "records",
        "inbox_status": INBOX_APPROVED,
        "request_id": None,
        "transaction_ids": [],
        "approved_at": now,
        "approved_by": actor_id,
        "rejected_at": None,
        "rejected_by": None,
        "rejection_reason": None,
        "security_rejected": False,
        "record": record_block,
        "materialized_paths": [browse_rel],
        "materialized_at": now,
    }
    await db.receipt_files.insert_one(doc)
    return meta


async def move_record_files(
    db: Any,
    base: Path,
    *,
    file_ids: list[str],
    destination: dict[str, Any],
    file_date: date | None = None,
) -> dict[str, Any]:
    """Move Records files into another destination (Cut → Paste).

    Updates ``record`` metadata and rematerializes the browse copy under the
    new ``records/…`` path. Primary ``files/`` bytes stay put. With
    *file_date* the files are also re-filed under that filing month
    (fixing a wrong "File as" date) — same folder or a new one.
    """
    ensure_records_workspace(base)
    root = attachments_root(base)
    moved = 0
    skipped = 0
    for raw in file_ids:
        fid = (raw or "").strip()
        if not fid:
            continue
        doc = await db.receipt_files.find_one({"_id": fid})
        if not doc or doc.get("trashed") is True:
            skipped += 1
            continue
        rec = doc.get("record") if isinstance(doc.get("record"), dict) else None
        if not rec:
            skipped += 1
            continue

        if file_date is not None:
            filed = datetime(file_date.year, file_date.month, file_date.day, tzinfo=UTC)
        else:
            filed = _effective_record_day(doc) or utcnow()
        stored_name = Path(str(doc.get("stored_path") or "")).name
        if not stored_name:
            skipped += 1
            continue
        # A file keeps the grouping it was filed with (moving / re-dating
        # never re-groups it).
        mode = record_grouping_of(rec)
        new_rel = _records_browse_rel(
            destination, stored_name=stored_name, when=filed, grouping=mode
        )
        new_abs = root / Path(*new_rel.split("/"))
        old_rel = str(rec.get("path") or "").replace("\\", "/").lstrip("/")
        primary = resolve_receipt_file_path(base, doc)

        try:
            new_abs.parent.mkdir(parents=True, exist_ok=True)
            src = primary if primary is not None and primary.is_file() else None
            if src is None and old_rel:
                candidate = root / Path(*old_rel.split("/"))
                if candidate.is_file():
                    src = candidate
            if src is None:
                skipped += 1
                continue
            if new_abs.resolve() != src.resolve():
                link_or_copy(src, new_abs)
        except OSError:
            skipped += 1
            continue

        path_slugs = [
            str(s)
            for s in (destination.get("path_slugs") or [])
            if str(s or "").strip()
        ]
        note_clean = str(rec.get("note") or "")
        if file_date is not None:
            file_date_iso = file_date.isoformat()
        else:
            file_date_iso = str(rec.get("file_date") or "") or (
                filed.date().isoformat() if isinstance(filed, datetime) else ""
            )
        new_record = {
            "kind": destination["kind"],
            "folder_id": destination.get("folder_id"),
            "ref_key": destination.get("ref_key") or "",
            "label": destination.get("label") or "",
            "slug": destination.get("slug") or "",
            "path_slugs": path_slugs,
            "path": new_rel,
            "note": note_clean,
            "file_date": file_date_iso,
            "grouping": mode,
        }
        # Preserve bridge flags if present
        if rec.get("from_approved"):
            new_record["from_approved"] = True

        mats = [
            str(p).replace("\\", "/")
            for p in (doc.get("materialized_paths") or [])
            if str(p or "").strip()
        ]
        mats = [p for p in mats if p != old_rel and p != new_rel]
        mats.append(new_rel)

        await db.receipt_files.update_one(
            {"_id": fid},
            {
                "$set": {
                    "record": new_record,
                    "materialized_paths": mats,
                    "materialized_at": utcnow(),
                }
            },
        )

        if old_rel and old_rel != new_rel:
            try:
                (root / Path(*old_rel.split("/"))).unlink(missing_ok=True)
            except OSError:
                pass
        moved += 1

    return {
        "moved": moved,
        "skipped": skipped,
        "requested": len(file_ids),
        # Echoed so clients can tell the re-file was applied (older APIs
        # silently ignored file_date and left files in their old month).
        "file_date": file_date.isoformat() if file_date is not None else None,
        "destination": {
            "kind": destination.get("kind"),
            "ref_key": destination.get("ref_key"),
            "folder_id": destination.get("folder_id"),
            "label": destination.get("label"),
        },
    }


def _effective_record_day(doc: dict[str, Any]) -> datetime | None:
    """Filing day for filters: record.file_date, else uploaded_at."""
    rec = doc.get("record") or {}
    raw = rec.get("file_date")
    if raw not in (None, ""):
        try:
            day = parse_record_file_date(raw)
            return datetime(day.year, day.month, day.day, tzinfo=UTC)
        except ValueError:
            pass
    uploaded = doc.get("uploaded_at")
    if isinstance(uploaded, datetime):
        if uploaded.tzinfo is None:
            return uploaded.replace(tzinfo=UTC)
        return uploaded.astimezone(UTC)
    if isinstance(uploaded, date):
        return datetime(uploaded.year, uploaded.month, uploaded.day, tzinfo=UTC)
    return None


def _serialize_record_file_row(
    doc: dict[str, Any], *, synthetic_record: dict[str, Any] | None = None
) -> dict[str, Any]:
    rec = synthetic_record if synthetic_record is not None else (doc.get("record") or {})
    return {
        "id": str(doc.get("_id")),
        "original_filename": doc.get("original_filename") or "",
        "content_type": doc.get("content_type") or "",
        "size": int(doc.get("size") or 0),
        "sha256": doc.get("sha256") or "",
        "stored_path": doc.get("stored_path") or "",
        "uploaded_at": doc.get("uploaded_at"),
        "source": doc.get("source") or ("approved" if synthetic_record else "records"),
        "inbox_status": doc.get("inbox_status") or INBOX_APPROVED,
        "record": {
            "kind": rec.get("kind") or "",
            "folder_id": rec.get("folder_id"),
            "ref_key": rec.get("ref_key") or "",
            "label": rec.get("label") or "",
            "slug": rec.get("slug") or "",
            "path_slugs": list(rec.get("path_slugs") or []),
            "path": rec.get("path") or "",
            "note": rec.get("note") or "",
            "file_date": rec.get("file_date") or None,
            "grouping": record_grouping_of(rec),
            "from_approved": bool(rec.get("from_approved")),
        },
    }


async def _approved_bridge_files(
    db: Any,
    *,
    kind: str,
    ref_key: str,
    q: str = "",
    date_from: date | datetime | None = None,
    date_to: date | datetime | None = None,
    limit: int = 200,
    exclude_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Approved chase receipts that belong under an Item/Supplier Records folder.

    Matching: linked transaction ``item`` (item folders) or ``payee`` (supplier).
    """
    key = (kind or "").strip().lower()
    needle_key = " ".join((ref_key or "").split())
    if key not in {"item", "supplier"} or not needle_key:
        return []

    query: dict[str, Any] = {
        "inbox_status": INBOX_APPROVED,
        "security_rejected": {"$ne": True},
        "trashed": {"$ne": True},
        "$or": [
            {"record": {"$exists": False}},
            {"record": None},
        ],
    }
    start = _as_day_start(date_from)
    end = _as_day_end(date_to)
    if start is not None or end is not None:
        span: dict[str, Any] = {}
        if start is not None:
            span["$gte"] = start
        if end is not None:
            span["$lte"] = end
        query["uploaded_at"] = span
    name_q = (q or "").strip()
    if name_q:
        query["original_filename"] = {"$regex": re.escape(name_q), "$options": "i"}

    fetch_n = min(800, max(limit * 4, limit))
    docs = (
        await db.receipt_files.find(query)
        .sort("uploaded_at", -1)
        .limit(fetch_n)
        .to_list(length=fetch_n)
    )
    if not docs:
        return []

    from .receipt_ops import _linked_entry_summaries_for_files

    linked = await _linked_entry_summaries_for_files(db, docs)
    target = needle_key.casefold()
    slug = record_slug(needle_key)
    skip = exclude_ids or set()
    out: list[dict[str, Any]] = []
    for doc in docs:
        fid = str(doc.get("_id") or "")
        if not fid or fid in skip:
            continue
        entries = list(linked.get(fid) or [])
        matched = False
        for entry in entries:
            if key == "item":
                value = str(entry.get("item") or "").strip()
            else:
                value = str(entry.get("payee") or "").strip()
            if value and value.casefold() == target:
                matched = True
                break
        if not matched:
            # Fallback: approved browse path contains the item folder segment
            for mp in doc.get("materialized_paths") or []:
                text = str(mp or "").replace("\\", "/")
                if f"/{_folder_segment(needle_key)}/" in f"/{text}/":
                    matched = True
                    break
        if not matched:
            continue
        path = ""
        for mp in doc.get("materialized_paths") or []:
            text = str(mp or "").replace("\\", "/").lstrip("/")
            if text.startswith("approved/"):
                path = text
                break
            if text and not path:
                path = f"approved/{text}" if not text.startswith("approved/") else text
        out.append(
            _serialize_record_file_row(
                doc,
                synthetic_record={
                    "kind": key,
                    "folder_id": None,
                    "ref_key": needle_key,
                    "label": needle_key,
                    "slug": slug,
                    "path_slugs": [slug],
                    "path": path,
                    "note": "",
                    "from_approved": True,
                },
            )
        )
        if len(out) >= limit:
            break
    return out


async def custom_folder_subtree_ids(db: Any, folder_id: str) -> list[str]:
    """``folder_id`` plus every live descendant custom folder id."""
    root = (folder_id or "").strip()
    if not root:
        return []
    children: dict[str, list[str]] = {}
    for row in await list_custom_folders(db):
        cid = str(row.get("id") or "").strip()
        if cid:
            children.setdefault(str(row.get("parent_id") or ""), []).append(cid)
    out: list[str] = []
    seen: set[str] = set()
    stack = [root]
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        out.append(cur)
        stack.extend(children.get(cur) or [])
    return out


async def _record_scope_query(
    db: Any,
    *,
    kind: str = "",
    ref_key: str = "",
    folder_id: str = "",
    include_subfolders: bool = False,
) -> dict[str, Any]:
    """Base Mongo filter for live Records files in one destination."""
    query: dict[str, Any] = {
        "record": {"$exists": True, "$ne": None},
        "security_rejected": {"$ne": True},
        "trashed": {"$ne": True},
    }
    kind_key = (kind or "").strip().lower()
    if kind_key:
        if kind_key not in RECORD_KINDS:
            raise ValueError("kind must be item, supplier, separate, or custom")
        query["record.kind"] = kind_key
    fid = (folder_id or "").strip()
    if fid:
        if include_subfolders:
            ids = await custom_folder_subtree_ids(db, fid)
            query["record.folder_id"] = {"$in": ids or [fid]}
        else:
            query["record.folder_id"] = fid
    rk = " ".join((ref_key or "").split())
    if rk:
        query["record.ref_key"] = rk
    return query


def _record_month_key(doc: dict[str, Any]) -> str:
    """``YYYY-MM`` filing month (record.file_date, else uploaded_at) or ``unknown``."""
    day = _effective_record_day(doc)
    return day.strftime("%Y-%m") if day is not None else "unknown"


async def list_record_months(
    db: Any,
    *,
    kind: str = "",
    ref_key: str = "",
    folder_id: str = "",
    include_subfolders: bool = False,
    include_approved: bool = True,
) -> list[dict[str, Any]]:
    """Every filing month in a destination with file count + bytes.

    Built from the whole destination (no page cap), so the Year → Month
    browse never loses months when a newer upload batch lands.
    """
    query = await _record_scope_query(
        db,
        kind=kind,
        ref_key=ref_key,
        folder_id=folder_id,
        include_subfolders=include_subfolders,
    )
    docs = await db.receipt_files.find(
        query,
        {"record.file_date": 1, "uploaded_at": 1, "size": 1},
    ).to_list(length=None)
    buckets: dict[str, dict[str, int]] = {}

    def _add(doc: dict[str, Any], size: Any) -> None:
        key = _record_month_key(doc)
        row = buckets.setdefault(key, {"file_count": 0, "total_size": 0})
        row["file_count"] += 1
        row["total_size"] += int(size or 0)

    seen: set[str] = set()
    for doc in docs:
        seen.add(str(doc.get("_id") or ""))
        _add(doc, doc.get("size"))

    kind_key = (kind or "").strip().lower()
    rk = " ".join((ref_key or "").split())
    if include_approved and kind_key in {"item", "supplier"} and rk and not folder_id:
        bridged = await _approved_bridge_files(
            db, kind=kind_key, ref_key=rk, limit=2_000, exclude_ids=seen
        )
        for row in bridged:
            _add(row, row.get("size"))

    out: list[dict[str, Any]] = []
    for key in sorted(buckets):
        stats = buckets[key]
        out.append(
            {
                "month_key": key,
                "year": key[:4] if key != "unknown" else "unknown",
                "file_count": stats["file_count"],
                "total_size": stats["total_size"],
            }
        )
    return out


async def list_record_periods(
    db: Any,
    *,
    kind: str = "",
    ref_key: str = "",
    folder_id: str = "",
    include_subfolders: bool = False,
    include_approved: bool = True,
) -> list[dict[str, Any]]:
    """Every (grouping, period) bucket in a destination with count + bytes.

    ``period_key`` is ``YYYY-MM-DD`` for day, ``YYYY-MM`` for month, ``YYYY``
    for year, ``""`` for flat, and ``unknown`` for dated modes without a usable
    date. Drives the Folder → Year → Month → Day browse, where each file sits
    at the level of the grouping it was filed with.
    """
    query = await _record_scope_query(
        db,
        kind=kind,
        ref_key=ref_key,
        folder_id=folder_id,
        include_subfolders=include_subfolders,
    )
    docs = await db.receipt_files.find(
        query,
        {"record.file_date": 1, "record.grouping": 1, "uploaded_at": 1, "size": 1},
    ).to_list(length=None)
    buckets: dict[tuple[str, str], dict[str, int]] = {}

    def _add(doc: dict[str, Any], size: Any, mode: str) -> None:
        if mode == "flat":
            key = ""
        else:
            day = _effective_record_day(doc)
            if day is None:
                key = "unknown"
            elif mode == "day":
                key = day.strftime("%Y-%m-%d")
            elif mode == "year":
                key = day.strftime("%Y")
            else:
                key = day.strftime("%Y-%m")
        row = buckets.setdefault((mode, key), {"file_count": 0, "total_size": 0})
        row["file_count"] += 1
        row["total_size"] += int(size or 0)

    seen: set[str] = set()
    for doc in docs:
        seen.add(str(doc.get("_id") or ""))
        _add(doc, doc.get("size"), record_grouping_of(doc))

    kind_key = (kind or "").strip().lower()
    rk = " ".join((ref_key or "").split())
    if include_approved and kind_key in {"item", "supplier"} and rk and not folder_id:
        bridged = await _approved_bridge_files(
            db, kind=kind_key, ref_key=rk, limit=2_000, exclude_ids=seen
        )
        for row in bridged:
            _add(row, row.get("size"), DEFAULT_RECORD_GROUPING)

    order = {g: i for i, g in enumerate(RECORD_GROUPINGS)}
    return [
        {"grouping": mode, "period_key": key, **stats}
        for (mode, key), stats in sorted(
            buckets.items(), key=lambda kv: (order.get(kv[0][0], 9), kv[0][1])
        )
    ]


async def list_record_files(
    db: Any,
    *,
    kind: str = "",
    ref_key: str = "",
    folder_id: str = "",
    q: str = "",
    date_from: date | datetime | None = None,
    date_to: date | datetime | None = None,
    limit: int = 200,
    offset: int = 0,
    exclude_ids: set[str] | None = None,
    include_approved: bool = True,
    include_subfolders: bool = False,
    grouping: str | list[str] | None = None,
) -> list[dict[str, Any]]:
    """Files in a destination; *grouping* (``"month,day"``) limits by mode."""
    query = await _record_scope_query(
        db,
        kind=kind,
        ref_key=ref_key,
        folder_id=folder_id,
        include_subfolders=include_subfolders,
    )
    groupings = _parse_grouping_filter(grouping)
    if groupings:
        query["$and"] = list(query.get("$and") or []) + [
            _grouping_mongo_clause(groupings)
        ]
        # Approved chase receipts bridged into Items/Suppliers browse by month.
        if DEFAULT_RECORD_GROUPING not in groupings:
            include_approved = False
    kind_key = (kind or "").strip().lower()
    fid = (folder_id or "").strip()
    rk = " ".join((ref_key or "").split())

    skip_ids = {str(x).strip() for x in (exclude_ids or set()) if str(x or "").strip()}
    if skip_ids:
        oids: list[ObjectId] = []
        for raw in skip_ids:
            try:
                oids.append(ObjectId(raw))
            except Exception:
                continue
        if oids:
            query["_id"] = {"$nin": oids}

    start = _as_day_start(date_from)
    end = _as_day_end(date_to)
    # Push filing-day filter into Mongo so offset/batch paging stays correct.
    if start is not None or end is not None:
        fd_clause: dict[str, Any] = {}
        up_clause: dict[str, Any] = {}
        if start is not None:
            fd_clause["$gte"] = start.strftime("%Y-%m-%d")
            up_clause["$gte"] = start
        if end is not None:
            fd_clause["$lte"] = end.strftime("%Y-%m-%d")
            up_clause["$lte"] = end
        query["$and"] = list(query.get("$and") or []) + [
            {
                "$or": [
                    {"record.file_date": fd_clause},
                    {
                        "$and": [
                            {
                                "$or": [
                                    {"record.file_date": {"$exists": False}},
                                    {"record.file_date": None},
                                    {"record.file_date": ""},
                                ]
                            },
                            {"uploaded_at": up_clause},
                        ]
                    },
                ]
            }
        ]

    needle = (q or "").strip()
    # Page size for UI / batch export — not a hard ceiling on total export size.
    cap = max(1, min(int(limit), 2_000))
    skip_n = max(0, int(offset or 0))
    if needle:
        from .receipt_ops import find_receipt_files_matching_name

        # Name search helpers don't always honor skip; over-fetch then slice.
        fetch_n = min(10_000, skip_n + cap)
        docs = await find_receipt_files_matching_name(
            db, query, needle, limit=fetch_n
        )
        docs = docs[skip_n : skip_n + cap]
    else:
        cursor = db.receipt_files.find(query).sort(
            [("uploaded_at", -1), ("_id", -1)]
        )
        # Only chain skip when needed — lightweight test doubles may omit it.
        if skip_n > 0 and hasattr(cursor, "skip"):
            cursor = cursor.skip(skip_n)
        docs = await cursor.limit(cap).to_list(length=cap)
    # Belt-and-suspenders day filter (covers odd legacy rows).
    if start is not None or end is not None:
        filtered: list[dict[str, Any]] = []
        for doc in docs:
            effective = _effective_record_day(doc)
            if effective is None:
                continue
            if start is not None and effective < start:
                continue
            if end is not None and effective > end:
                continue
            filtered.append(doc)
        docs = filtered
    items: list[dict[str, Any]] = [_serialize_record_file_row(doc) for doc in docs]
    if skip_ids:
        items = [row for row in items if str(row.get("id") or "") not in skip_ids]
    seen = {str(row.get("id") or "") for row in items} | skip_ids

    if (
        include_approved
        and kind_key in {"item", "supplier"}
        and rk
        and not fid
        and len(items) < cap
        and skip_n == 0
    ):
        bridged = await _approved_bridge_files(
            db,
            kind=kind_key,
            ref_key=rk,
            q=needle,
            date_from=date_from,
            date_to=date_to,
            limit=cap - len(items),
            exclude_ids=seen,
        )
        items.extend(bridged)
        items.sort(
            key=lambda row: row.get("uploaded_at") or datetime.min.replace(tzinfo=UTC),
            reverse=True,
        )
        items = items[:cap]
    return items


def _pack_arcname(doc: dict[str, Any], *, used: set[str]) -> str:
    rec = doc.get("record") or {}
    preferred = str(rec.get("path") or "").replace("\\", "/").lstrip("/")
    # Real name only — the disk copy is "<id>_<name>", which is not what
    # people uploaded and should not come back in their ZIP.
    original = str(doc.get("original_filename") or "").strip()
    if preferred.startswith("records/"):
        folder = preferred.rsplit("/", 1)[0] if "/" in preferred else "records"
        leaf = safe_name(Path(original).name) if original else display_name(preferred)
        name = f"{folder}/{leaf}"
    else:
        kind = str(rec.get("kind") or "custom")
        disk = KIND_DISK.get(kind, "custom")
        slug = _folder_segment(str(rec.get("slug") or rec.get("ref_key") or "untitled"))
        leaf = safe_name(Path(original).name) if original else "file"
        name = f"records/{disk}/{slug}/{leaf}"
    return unique_name(name, used)


def _zip_compress_type_for(name: str) -> int:
    """STORE for already-compressed payloads; DEFLATE only when it helps."""
    suf = Path(name or "").suffix.lower()
    if suf in _ZIP_STORE_SUFFIXES:
        return zipfile.ZIP_STORED
    return zipfile.ZIP_DEFLATED


async def build_records_pack(
    db: Any,
    base: Path,
    *,
    kind: str = "",
    ref_key: str = "",
    folder_id: str = "",
    q: str = "",
    date_from: date | datetime | None = None,
    date_to: date | datetime | None = None,
    grouping: str | list[str] | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """ZIP Records filings — pages through matches (no hard file-count ceiling)."""
    ensure_records_workspace(base)
    used: set[str] = set()
    copied = 0
    missing = 0
    offset = 0
    page = _PACK_PAGE_SIZE

    # Spooled file keeps small packs in RAM and large audit packs on disk.
    spool = tempfile.SpooledTemporaryFile(max_size=32 * 1024 * 1024)
    with zipfile.ZipFile(
        spool, "w", compression=zipfile.ZIP_STORED, allowZip64=True
    ) as zf:
        while True:
            rows = await list_record_files(
                db,
                kind=kind,
                ref_key=ref_key,
                folder_id=folder_id,
                q=q,
                date_from=date_from,
                date_to=date_to,
                limit=page,
                offset=offset,
                include_approved=True,
                grouping=grouping,
            )
            if not rows:
                break
            ids = [str(r.get("id") or "") for r in rows if r.get("id")]
            docs: list[dict[str, Any]] = []
            if ids:
                # IDs may be ObjectId hex or app UUIDs — match either form.
                id_keys: list[Any] = []
                for fid in ids:
                    id_keys.append(fid)
                    try:
                        id_keys.append(ObjectId(fid))
                    except Exception:
                        pass
                docs = await db.receipt_files.find(
                    {"_id": {"$in": id_keys}}
                ).to_list(length=len(ids) + 10)
                order = {fid: i for i, fid in enumerate(ids)}
                docs.sort(
                    key=lambda d: order.get(str(d.get("_id")), 10_000)
                )
            for doc in docs:
                path = resolve_receipt_file_path(base, doc)
                if path is None or not path.is_file():
                    missing += 1
                    continue
                arc = _pack_arcname(doc, used=used)
                try:
                    zf.write(
                        path,
                        arcname=arc,
                        compress_type=_zip_compress_type_for(arc),
                    )
                    copied += 1
                except OSError:
                    missing += 1
            offset += len(rows)
            if len(rows) < page:
                break

        readme = (
            "Tahmeed Paperwork → Records pack\n"
            f"kind={kind or 'any'} ref_key={ref_key or '-'} "
            f"folder_id={folder_id or '-'} q={q or '-'}\n"
            f"files_copied={copied} missing={missing}\n"
        )
        zf.writestr("README.txt", readme)

    spool.seek(0)
    payload = spool.read()
    spool.close()
    digest = hashlib.sha256(payload).hexdigest()
    stamp = utcnow().strftime("%Y%m%d")
    kind_part = record_slug(kind or "all", fallback="all")
    dest_part = record_slug(ref_key or folder_id or "records", fallback="records")
    filename = f"tahmeed-records_{kind_part}_{dest_part}_{stamp}.zip"
    summary = {
        "filename": filename,
        "sha256": digest,
        "file_count": copied,
        "missing": missing,
        "kind": kind or "",
        "ref_key": ref_key or "",
        "folder_id": folder_id or "",
        "q": q or "",
        "bytes": len(payload),
    }
    return payload, summary
