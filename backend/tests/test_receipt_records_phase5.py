"""Paperwork → Records — folder upload + pack (Phase 5 regression)."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from bson import ObjectId

from app.receipt_ops import INBOX_APPROVED, list_inbox_files, list_storage_tree
from app.receipt_records_ops import (
    build_records_pack,
    create_custom_folder,
    discard_record_upload_batch,
    ensure_custom_folder_path,
    ensure_records_workspace,
    list_custom_folders,
    list_record_destinations,
    list_record_files,
    move_custom_folder,
    resolve_record_destination,
    store_record_file_bytes,
)


def _dig(doc: dict, key: str):
    if "." not in key:
        return key in doc, doc.get(key)
    cur: object = doc
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return False, None
        cur = cur[part]
    return True, cur


def _match(doc: dict, query: dict) -> bool:
    if "$and" in query:
        return all(_match(doc, clause) for clause in query["$and"])
    if "$or" in query:
        if not any(_match(doc, clause) for clause in query["$or"]):
            return False
        rest = {k: v for k, v in query.items() if k != "$or"}
        return _match(doc, rest) if rest else True
    for key, expected in query.items():
        present, actual = _dig(doc, key)
        if isinstance(expected, dict):
            if "$exists" in expected:
                if bool(expected["$exists"]) != present:
                    return False
            if "$ne" in expected and actual == expected["$ne"]:
                return False
            if "$in" in expected and actual not in expected["$in"]:
                return False
            if "$gte" in expected or "$lte" in expected:
                if "$gte" in expected and (actual is None or actual < expected["$gte"]):
                    return False
                if "$lte" in expected and (actual is None or actual > expected["$lte"]):
                    return False
            continue
        if actual != expected:
            return False
    return True


def _apply_update(doc: dict, update: dict) -> None:
    for key, value in (update.get("$set") or {}).items():
        if "." in key:  # dotted path, e.g. record.folder_id
            head, _, tail = key.partition(".")
            doc.setdefault(head, {})[tail] = value
        else:
            doc[key] = value
    for key in update.get("$unset") or {}:
        doc.pop(key, None)


class FakeColl:
    def __init__(self, documents: list[dict] | None = None) -> None:
        self.documents = list(documents or [])

    async def find_one(self, query: dict, projection: dict | None = None) -> dict | None:
        for doc in self.documents:
            if _match(doc, query):
                return dict(doc)
        return None

    async def insert_one(self, doc: dict):
        if "_id" not in doc:
            doc = {**doc, "_id": ObjectId()}
        self.documents.append(dict(doc))
        return SimpleNamespace(inserted_id=doc["_id"])

    async def update_one(self, query: dict, update: dict, **kwargs):  # noqa: ANN003
        for doc in self.documents:
            if not _match(doc, query):
                continue
            _apply_update(doc, update)
            return SimpleNamespace(modified_count=1)
        return SimpleNamespace(modified_count=0)

    async def update_many(self, query: dict, update: dict, **kwargs):  # noqa: ANN003
        n = 0
        for doc in self.documents:
            if not _match(doc, query):
                continue
            _apply_update(doc, update)
            n += 1
        return SimpleNamespace(modified_count=n)

    async def count_documents(self, query: dict) -> int:
        return sum(1 for doc in self.documents if _match(doc, query))

    async def delete_one(self, query: dict):
        for i, doc in enumerate(self.documents):
            if _match(doc, query):
                del self.documents[i]
                return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)

    def find(self, query: dict, projection: dict | None = None):
        docs = [dict(d) for d in self.documents if _match(d, query)]

        class _C:
            def __init__(self, rows: list[dict]) -> None:
                self._docs = rows

            def sort(self, *a, **k):  # noqa: ANN002, ANN003
                return self

            def limit(self, n: int):
                self._docs = self._docs[:n]
                return self

            async def to_list(self, length=None):  # noqa: ANN001
                if length is None:
                    return list(self._docs)
                return list(self._docs[:length])

        return _C(docs)

    def aggregate(self, pipeline: list[dict]):
        docs = [dict(d) for d in self.documents]
        for stage in pipeline:
            if "$match" in stage:
                docs = [d for d in docs if _match(d, stage["$match"])]
            elif "$group" in stage:
                grouped: dict[tuple, dict] = {}
                spec = stage["$group"]
                id_spec = spec.get("_id") or {}
                for doc in docs:
                    if isinstance(id_spec, dict):
                        key_parts = []
                        for alias, path in id_spec.items():
                            _p, val = _dig(doc, str(path).lstrip("$"))
                            key_parts.append((alias, val))
                        key = tuple(key_parts)
                        row = grouped.setdefault(
                            key,
                            {
                                "_id": {a: v for a, v in key_parts},
                                "count": 0,
                            },
                        )
                    else:
                        row = grouped.setdefault(
                            ("_all",),
                            {"_id": id_spec, "count": 0},
                        )
                    if "count" in spec and "$sum" in (spec.get("count") or {}):
                        row["count"] = int(row.get("count") or 0) + int(
                            spec["count"]["$sum"]
                        )
                    if "total_size" in spec:
                        sum_spec = spec.get("total_size") or {}
                        add = 0
                        if isinstance(sum_spec, dict) and "$sum" in sum_spec:
                            s = sum_spec["$sum"]
                            if isinstance(s, dict) and "$ifNull" in s:
                                path = str((s["$ifNull"] or [None])[0] or "").lstrip(
                                    "$"
                                )
                                _p, val = _dig(doc, path)
                                add = int(val or 0)
                            else:
                                add = int(s or 0)
                        row["total_size"] = int(row.get("total_size") or 0) + add
                docs = list(grouped.values())

        class _Agg:
            def __init__(self, rows: list[dict]) -> None:
                self._docs = rows
                self._i = 0

            def __aiter__(self):
                self._i = 0
                return self

            async def __anext__(self):
                if self._i >= len(self._docs):
                    raise StopAsyncIteration
                row = self._docs[self._i]
                self._i += 1
                return row

            async def to_list(self, length=None):  # noqa: ANN001
                if length is None:
                    return list(self._docs)
                return list(self._docs[:length])

        return _Agg(docs)


class FakeDB:
    def __init__(self) -> None:
        self.receipt_files = FakeColl()
        self.receipt_record_folders = FakeColl()
        self.categories = FakeColl()
        self.transactions = FakeColl()
        self.receipt_requests = FakeColl()


@pytest.mark.asyncio
async def test_records_upload_excluded_from_inbox_and_packable(tmp_path: Path) -> None:
    db = FakeDB()
    base = tmp_path / "attachments"
    ensure_records_workspace(base)

    folder = await create_custom_folder(db, label="Supplier Pays")
    dest = await resolve_record_destination(
        db, kind="custom", folder_id=folder["id"]
    )
    content = b"%PDF-1.4 records-test"
    meta = await store_record_file_bytes(
        db,
        base,
        filename="invoice.pdf",
        content=content,
        destination=dest,
    )
    assert meta["id"]
    assert (meta.get("record") or {}).get("kind") == "custom"

    inbox = await list_inbox_files(db, status="all", limit=50)
    assert all(str(r.get("id")) != meta["id"] for r in inbox)

    listed = await list_record_files(db, kind="custom", folder_id=folder["id"])
    assert len(listed) == 1
    assert listed[0]["original_filename"] == "invoice.pdf"

    tree = await list_storage_tree(db, base, prefix="")
    names = {f["name"] for f in tree["folders"]}
    assert "records" in names

    payload, summary = await build_records_pack(
        db, base, kind="custom", folder_id=folder["id"]
    )
    assert summary["file_count"] == 1
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        names = zf.namelist()
        assert "README.txt" in names
        assert any(n.endswith("invoice.pdf") or "invoice" in n for n in names)
        pdfs = [n for n in names if n.lower().endswith(".pdf")]
        assert pdfs
        assert zf.read(pdfs[0]).startswith(b"%PDF")


@pytest.mark.asyncio
async def test_nested_custom_folder_path_and_disk(tmp_path: Path) -> None:
    db = FakeDB()
    base = tmp_path / "attachments"
    ensure_records_workspace(base)

    leaf = await ensure_custom_folder_path(db, path="Contracts/2026")
    assert leaf["label"] == "2026"
    assert leaf["depth"] == 1
    assert leaf["path_labels"] == ["Contracts", "2026"]
    assert leaf["display_label"] == "Contracts / 2026"
    assert leaf["parent_id"]

    folders = await list_custom_folders(db)
    assert len(folders) == 2
    assert {f["label"] for f in folders} == {"Contracts", "2026"}

    dest = await resolve_record_destination(db, kind="custom", folder_id=leaf["id"])
    assert dest["path_slugs"] == ["contracts", "2026"]
    meta = await store_record_file_bytes(
        db,
        base,
        filename="deal.pdf",
        content=b"%PDF-1.4 nested",
        destination=dest,
    )
    path = str((meta.get("record") or {}).get("path") or "")
    assert path.startswith("records/custom/contracts/2026/")
    assert (base / Path(*path.split("/"))).is_file()

    # Same path reuses folders
    again = await ensure_custom_folder_path(db, path="Contracts/2026")
    assert again["id"] == leaf["id"]
    assert len(await list_custom_folders(db)) == 2


@pytest.mark.asyncio
async def test_custom_folder_limits_fit_big_imported_trees(tmp_path: Path) -> None:
    """Deep paths, long names and 500+ folders (a whole receipts drive) fit."""
    db = FakeDB()
    base = tmp_path / "attachments"
    ensure_records_workspace(base)
    deep = await ensure_custom_folder_path(
        db, path="/".join(f"L{i}" for i in range(20))
    )
    assert deep["depth"] == 19
    long_name = "Bank - Cheques & Payment Orders " + "x" * 180
    made = await create_custom_folder(db, label=long_name, parent_id=deep["id"])
    assert made["label"] == long_name
    root = await create_custom_folder(db, label="Sorted")
    for i in range(520):
        await create_custom_folder(db, label=f"Folder {i}", parent_id=root["id"])
    assert len(await list_custom_folders(db)) == 21 + 1 + 520
    # A 12-deep tree can still be moved under the 20-deep one (chain > 12).
    branch = await ensure_custom_folder_path(
        db, path="/".join(f"B{i}" for i in range(12))
    )
    top = next(
        f for f in await list_custom_folders(db)
        if f["label"] == "B0" and not f.get("parent_id")
    )
    await move_custom_folder(db, base, ObjectId(top["id"]), parent_id=deep["id"])
    moved = next(f for f in await list_custom_folders(db) if f["id"] == branch["id"])
    assert moved["depth"] == 31


@pytest.mark.asyncio
async def test_records_file_date_controls_browse_month(tmp_path: Path) -> None:
    """Backlog filing: January file_date → …/2026/01/ even when uploaded later."""
    from datetime import date as date_cls

    db = FakeDB()
    base = tmp_path / "attachments"
    ensure_records_workspace(base)
    dest = await resolve_record_destination(db, kind="item", ref_key="Diesel")
    meta = await store_record_file_bytes(
        db,
        base,
        filename="jan-fuel.pdf",
        content=b"%PDF-1.4 january-backlog",
        destination=dest,
        file_date=date_cls(2026, 1, 15),
    )
    path = str((meta.get("record") or {}).get("path") or "")
    assert "/2026/01/" in path
    assert (meta.get("record") or {}).get("file_date") == "2026-01-15"
    assert (base / Path(*path.split("/"))).is_file()

    listed = await list_record_files(
        db,
        kind="item",
        ref_key="Diesel",
        date_from=date_cls(2026, 1, 1),
        date_to=date_cls(2026, 1, 31),
    )
    assert any(r["id"] == meta["id"] for r in listed)


@pytest.mark.asyncio
async def test_records_item_lists_approved_chase_receipt(tmp_path: Path) -> None:
    db = FakeDB()
    base = tmp_path / "attachments"
    ensure_records_workspace(base)
    tx_id = ObjectId()
    file_id = "approved_diesel_1"

    db.transactions.documents.append(
        {
            "_id": tx_id,
            "date": __import__("datetime").datetime(2026, 5, 1, 10, 0, 0),
            "amount": 100,
            "currency": "TZS",
            "item": "Diesel",
            "payee": "Shell",
            "ownership": "ALI",
            "attachments": [{"id": file_id, "file_id": file_id, "filename": "fuel.pdf"}],
            "receipt_status": "received",
            "trashed": False,
        }
    )
    db.receipt_files.documents.append(
        {
            "_id": file_id,
            "original_filename": "fuel.pdf",
            "inbox_status": INBOX_APPROVED,
            "uploaded_at": __import__("datetime").datetime(
                2026, 5, 1, 12, 0, 0, tzinfo=__import__("datetime").timezone.utc
            ),
            "transaction_ids": [tx_id],
            "security_rejected": False,
            "size": 12,
            "stored_path": "files/fuel.pdf",
            "materialized_paths": ["approved/2026/05/Diesel/fuel.pdf"],
        }
    )

    # Also file a Records-native document under Diesel
    dest = await resolve_record_destination(db, kind="item", ref_key="Diesel")
    await store_record_file_bytes(
        db,
        base,
        filename="policy.pdf",
        content=b"%PDF-1.4 policy",
        destination=dest,
    )

    listed = await list_record_files(db, kind="item", ref_key="Diesel", limit=50)
    ids = {row["id"] for row in listed}
    assert file_id in ids
    approved_row = next(r for r in listed if r["id"] == file_id)
    assert approved_row["record"]["from_approved"] is True
    assert any(r["original_filename"] == "policy.pdf" for r in listed)


@pytest.mark.asyncio
async def test_destinations_include_file_counts(tmp_path: Path) -> None:
    db = FakeDB()
    base = tmp_path / "attachments"
    ensure_records_workspace(base)
    db.categories.documents.append(
        {"_id": ObjectId(), "name": "Diesel", "sidebar_name": "Diesel", "is_supplier": False}
    )
    db.categories.documents.append(
        {"_id": ObjectId(), "name": "Empty Item", "is_supplier": False}
    )
    dest = await resolve_record_destination(db, kind="item", ref_key="Diesel")
    await store_record_file_bytes(
        db,
        base,
        filename="a.pdf",
        content=b"%PDF-1.4 a",
        destination=dest,
    )
    await store_record_file_bytes(
        db,
        base,
        filename="b.pdf",
        content=b"%PDF-1.4 b",
        destination=dest,
    )
    payload = await list_record_destinations(db)
    by_key = {r["ref_key"]: r for r in payload["items"]}
    assert by_key["Diesel"]["file_count"] == 2
    assert by_key["Diesel"]["total_size"] == len(b"%PDF-1.4 a") + len(b"%PDF-1.4 b")
    assert by_key["Empty Item"]["file_count"] == 0
    assert by_key["Empty Item"]["total_size"] == 0


@pytest.mark.asyncio
async def test_discard_record_upload_batch_removes_files(tmp_path: Path) -> None:
    db = FakeDB()
    base = tmp_path / "attachments"
    ensure_records_workspace(base)
    dest = await resolve_record_destination(db, kind="item", ref_key="Oil")
    first = await store_record_file_bytes(
        db,
        base,
        filename="one.pdf",
        content=b"%PDF-1.4 one",
        destination=dest,
    )
    second = await store_record_file_bytes(
        db,
        base,
        filename="two.pdf",
        content=b"%PDF-1.4 two",
        destination=dest,
    )
    path1 = base / Path(*str(first["record"]["path"]).split("/"))
    path2 = base / Path(*str(second["record"]["path"]).split("/"))
    assert path1.is_file() and path2.is_file()

    discarded = await discard_record_upload_batch(
        db, base, [first["id"], second["id"]]
    )
    assert discarded == 2
    assert await db.receipt_files.find_one({"_id": first["id"]}) is None
    assert await db.receipt_files.find_one({"_id": second["id"]}) is None
    assert not path1.exists()
    assert not path2.exists()


@pytest.mark.asyncio
async def test_record_months_cover_whole_folder_beyond_page_cap() -> None:
    """Prod bug: months vanished when >500 newer uploads pushed them off page 1.

    The month list must come from every file in the folder, not a capped page.
    """
    from datetime import UTC, datetime, timedelta

    from app.receipt_records_ops import list_record_months

    db = FakeDB()
    folder = await create_custom_folder(db, label="Covernotes")
    base_time = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    docs: list[dict] = []
    # 600 newest uploads filed as May; 40 older uploads filed as July 2026,
    # 3 filed as December 2025 — those would sit past a 500-row page.
    plan = [("2026-05-10", 600), ("2026-07-02", 40), ("2025-12-20", 3)]
    n = 0
    for file_date, count in plan:
        for _ in range(count):
            n += 1
            docs.append(
                {
                    "_id": ObjectId(),
                    "original_filename": f"cn-{n}.pdf",
                    "size": 1000,
                    "uploaded_at": base_time - timedelta(seconds=n),
                    "record": {
                        "kind": "custom",
                        "folder_id": folder["id"],
                        "file_date": file_date,
                    },
                }
            )
    db.receipt_files.documents.extend(docs)

    months = await list_record_months(db, kind="custom", folder_id=folder["id"])
    by_key = {m["month_key"]: m for m in months}
    assert set(by_key) == {"2025-12", "2026-05", "2026-07"}
    assert by_key["2026-07"]["file_count"] == 40
    assert by_key["2026-07"]["total_size"] == 40_000
    assert by_key["2025-12"]["year"] == "2025"
    assert [m["month_key"] for m in months] == sorted(by_key)

    # Opening July lists exactly July's files via its date bounds.
    from datetime import date as date_cls

    july = await list_record_files(
        db,
        kind="custom",
        folder_id=folder["id"],
        date_from=date_cls(2026, 7, 1),
        date_to=date_cls(2026, 7, 31),
        limit=2000,
    )
    assert len(july) == 40


@pytest.mark.asyncio
async def test_record_search_includes_subfolders(tmp_path: Path) -> None:
    db = FakeDB()
    base = tmp_path / "attachments"
    ensure_records_workspace(base)
    leaf = await ensure_custom_folder_path(db, path="Comesa/Kenya")
    parent_id = leaf["parent_id"]
    other = await create_custom_folder(db, label="ABSA")
    for folder_id, name in (
        (parent_id, "invoice-top.pdf"),
        (leaf["id"], "invoice-nested.pdf"),
        (other["id"], "invoice-elsewhere.pdf"),
    ):
        dest = await resolve_record_destination(db, kind="custom", folder_id=folder_id)
        await store_record_file_bytes(
            db, base, filename=name, content=b"%PDF-1.4 " + name.encode(), destination=dest
        )

    flat = await list_record_files(db, kind="custom", folder_id=parent_id)
    assert {r["original_filename"] for r in flat} == {"invoice-top.pdf"}

    deep = await list_record_files(
        db, kind="custom", folder_id=parent_id, include_subfolders=True
    )
    assert {r["original_filename"] for r in deep} == {
        "invoice-top.pdf",
        "invoice-nested.pdf",
    }


async def _covernotes_with_files(db, base, n: int = 3):
    from datetime import date as date_cls

    folder = await create_custom_folder(db, label="Covernotes")
    sub = await create_custom_folder(db, label="Kenya", parent_id=folder["id"])
    ids = []
    for i, fid in enumerate([folder["id"]] * n + [sub["id"]]):
        dest = await resolve_record_destination(db, kind="custom", folder_id=fid)
        meta = await store_record_file_bytes(
            db,
            base,
            filename=f"cn-{i}.pdf",
            content=b"%PDF-1.4 cn " + str(i).encode(),
            destination=dest,
            file_date=date_cls(2026, 5, 10),
        )
        ids.append(meta["id"])
    return folder, sub, ids


@pytest.mark.asyncio
async def test_deleted_folder_shows_as_one_trash_row_and_restores_whole(tmp_path: Path) -> None:
    """Prod accident: Covernotes cascade-deleted. Trash must show the folder,
    and restoring it must bring files back INTO Records (not orphaned)."""
    from app.receipt_records_ops import (
        delete_custom_folder,
        list_trash_view,
        restore_trashed_folder,
    )

    db = FakeDB()
    base = tmp_path / "attachments"
    ensure_records_workspace(base)
    folder, sub, ids = await _covernotes_with_files(db, base)

    await delete_custom_folder(db, ObjectId(folder["id"]), cascade=True)
    assert await list_record_files(db, kind="custom", folder_id=folder["id"]) == []

    view = await list_trash_view(db)
    assert view["items"] == []  # no loose files: they are inside the folder row
    assert len(view["folders"]) == 1
    row = view["folders"][0]
    assert row["label"] == "Covernotes" and row["file_count"] == 4
    assert row["subfolders"] == 1
    inside = await list_trash_view(db, folder_id=folder["id"])
    assert {i["id"] for i in inside["items"]} == set(ids)

    result = await restore_trashed_folder(db, folder["id"])
    assert result["restored"] == 4 and result["revived_folders"] == 2
    live = {f["id"] for f in await list_custom_folders(db)}
    assert {folder["id"], sub["id"]} <= live
    back = await list_record_files(
        db, kind="custom", folder_id=folder["id"], include_subfolders=True
    )
    assert {r["id"] for r in back} == set(ids)
    assert (await list_trash_view(db))["folders"] == []


@pytest.mark.asyncio
async def test_restoring_one_file_revives_its_folder(tmp_path: Path) -> None:
    from app.receipt_ops import restore_trashed_receipt_files
    from app.receipt_records_ops import delete_custom_folder, revive_folders_for_files

    db = FakeDB()
    base = tmp_path / "attachments"
    ensure_records_workspace(base)
    folder, _sub, ids = await _covernotes_with_files(db, base)
    await delete_custom_folder(db, ObjectId(folder["id"]), cascade=True)

    await restore_trashed_receipt_files(db, file_ids=[ids[0]])
    await revive_folders_for_files(db, [ids[0]])
    listed = await list_record_files(db, kind="custom", folder_id=folder["id"])
    assert [r["id"] for r in listed] == [ids[0]]
    assert folder["id"] in {f["id"] for f in await list_custom_folders(db)}


@pytest.mark.asyncio
async def test_restore_merges_into_recreated_folder(tmp_path: Path) -> None:
    """User re-created "Covernotes" after the delete: restore joins it."""
    from app.receipt_records_ops import delete_custom_folder, restore_trashed_folder

    db = FakeDB()
    base = tmp_path / "attachments"
    ensure_records_workspace(base)
    folder, _sub, ids = await _covernotes_with_files(db, base)
    await delete_custom_folder(db, ObjectId(folder["id"]), cascade=True)
    again = await create_custom_folder(db, label="Covernotes")

    result = await restore_trashed_folder(db, folder["id"])
    assert result["merged_folders"] == 1
    names = [f["label"] for f in await list_custom_folders(db) if not f["parent_id"]]
    assert names.count("Covernotes") == 1
    back = await list_record_files(
        db, kind="custom", folder_id=again["id"], include_subfolders=True
    )
    assert {r["id"] for r in back} == set(ids)


@pytest.mark.asyncio
async def test_refile_moves_files_to_another_month(tmp_path: Path) -> None:
    """Wrong "File as" date: re-file into the right month, same folder."""
    from datetime import date as date_cls

    from app.receipt_records_ops import list_record_months, move_record_files

    db = FakeDB()
    base = tmp_path / "attachments"
    ensure_records_workspace(base)
    folder, _sub, ids = await _covernotes_with_files(db, base, n=2)
    dest = await resolve_record_destination(db, kind="custom", folder_id=folder["id"])

    result = await move_record_files(
        db, base, file_ids=ids[:2], destination=dest, file_date=date_cls(2026, 6, 3)
    )
    assert result["moved"] == 2
    assert result["file_date"] == "2026-06-03"
    months = {
        m["month_key"]: m["file_count"]
        for m in await list_record_months(db, kind="custom", folder_id=folder["id"])
    }
    assert months == {"2026-06": 2}
    moved = await list_record_files(db, kind="custom", folder_id=folder["id"])
    for row in moved:
        assert row["record"]["file_date"] == "2026-06-03"
        assert "/2026/06/" in row["record"]["path"]
        assert (base / Path(*row["record"]["path"].split("/"))).is_file()


@pytest.mark.asyncio
async def test_old_restore_all_orphans_are_healed_on_load(tmp_path: Path) -> None:
    """Prod state: an older API's Restore all un-trashed ~1k files but left
    Covernotes deleted → files in Receipt storage, none in Records. Loading
    Records destinations must repair it."""
    from app.receipt_ops import restore_all_trashed_receipt_files
    from app.receipt_records_ops import delete_custom_folder

    db = FakeDB()
    base = tmp_path / "attachments"
    ensure_records_workspace(base)
    folder, sub, ids = await _covernotes_with_files(db, base)
    await delete_custom_folder(db, ObjectId(folder["id"]), cascade=True)
    await restore_all_trashed_receipt_files(db)  # old behaviour: no folder revive
    assert folder["id"] not in {f["id"] for f in await list_custom_folders(db)}

    payload = await list_record_destinations(db)

    custom = {r["id"]: r for r in payload["custom"]}
    assert folder["id"] in custom and sub["id"] in custom
    back = await list_record_files(
        db, kind="custom", folder_id=folder["id"], include_subfolders=True
    )
    assert {r["id"] for r in back} == set(ids)


@pytest.mark.asyncio
async def test_move_folder_relocates_subtree_and_browse_copies(tmp_path: Path) -> None:
    from app.receipt_records_ops import move_custom_folder

    db = FakeDB()
    base = tmp_path / "attachments"
    ensure_records_workspace(base)
    folder, sub, ids = await _covernotes_with_files(db, base)
    target = await create_custom_folder(db, label="Insurance")

    moved = await move_custom_folder(db, base, ObjectId(folder["id"]), parent_id=target["id"])

    assert moved["display_label"] == "Insurance / Covernotes"
    assert moved["moved_files"] == 4
    for row in await list_record_files(
        db, kind="custom", folder_id=folder["id"], include_subfolders=True
    ):
        path = row["record"]["path"]
        assert path.startswith("records/custom/insurance/covernotes/"), path
        assert (base / Path(*path.split("/"))).is_file()
    # Into its own subfolder → refused; back to the top level → fine.
    with pytest.raises(ValueError):
        await move_custom_folder(db, base, ObjectId(folder["id"]), parent_id=sub["id"])
    top = await move_custom_folder(db, base, ObjectId(folder["id"]), parent_id=None)
    assert top["display_label"] == "Covernotes"


@pytest.mark.asyncio
async def test_staged_file_is_moved_and_browse_entry_is_a_link(tmp_path: Path) -> None:
    """Chunked uploads: no second write, and Records takes the space once."""
    import os

    db = FakeDB()
    base = tmp_path / "attachments"
    ensure_records_workspace(base)
    folder = await create_custom_folder(db, label="Docs")
    dest = await resolve_record_destination(db, kind="custom", folder_id=folder["id"])
    staged = tmp_path / "data.part"
    body = b"%PDF-1.4 staged body"
    staged.write_bytes(body)
    meta = await store_record_file_bytes(
        db, base, filename="a.pdf", content=body, destination=dest, staged_path=staged
    )
    primary = base / Path(*meta["stored_path"].split("/"))
    browse = base / Path(*meta["record"]["path"].split("/"))
    assert not staged.exists()  # moved, not copied
    assert primary.read_bytes() == body
    assert os.path.samefile(primary, browse)  # hard link → one copy on disk
    # Deleting the browse entry keeps the primary file.
    browse.unlink()
    assert primary.read_bytes() == body


@pytest.mark.asyncio
async def test_changed_bytes_are_written_not_moved(tmp_path: Path) -> None:
    """JPEG EXIF is stripped, so the staged original must not be stored."""
    db = FakeDB()
    base = tmp_path / "attachments"
    ensure_records_workspace(base)
    folder = await create_custom_folder(db, label="Pics")
    dest = await resolve_record_destination(db, kind="custom", folder_id=folder["id"])
    exif = b"\xff\xe1\x00\x08Exif\x00\x00"
    body = b"\xff\xd8" + exif + b"\xff\xda\x00\x02DATA\xff\xd9"
    staged = tmp_path / "data.part"
    staged.write_bytes(body)
    meta = await store_record_file_bytes(
        db, base, filename="p.jpg", content=body, destination=dest, staged_path=staged
    )
    primary = base / Path(*meta["stored_path"].split("/"))
    assert staged.exists()  # left for the session cleanup
    assert b"Exif" not in primary.read_bytes()
