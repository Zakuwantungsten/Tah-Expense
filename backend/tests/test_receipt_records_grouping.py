"""Records upload grouping: by date / month / year / flat (no date folders)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from app.receipt_records_ops import (
    list_record_destinations,
    list_record_files,
    list_record_periods,
    move_record_files,
    remember_record_grouping,
    resolve_record_destination,
    store_record_file_bytes,
    ensure_records_workspace,
)
from tests.test_receipt_records_phase5 import FakeColl, FakeDB


class _UpsertColl(FakeColl):
    async def update_one(self, query, update, **kwargs):  # noqa: ANN001, ANN003
        res = await super().update_one(query, update)
        if res.modified_count == 0 and kwargs.get("upsert"):
            await self.insert_one({**query, **(update.get("$set") or {})})
        return res


def _db() -> FakeDB:
    db = FakeDB()
    db.receipt_record_groupings = _UpsertColl()
    return db


async def _store(db, base, dest, name: str, mode: str, day: date) -> dict:
    return await store_record_file_bytes(
        db,
        base,
        filename=name,
        content=b"%PDF-1.4 " + name.encode(),
        destination=dest,
        file_date=day,
        grouping=mode,
    )


@pytest.mark.asyncio
async def test_each_grouping_picks_its_disk_folder(tmp_path: Path) -> None:
    db = _db()
    base = tmp_path / "attachments"
    ensure_records_workspace(base)
    dest = await resolve_record_destination(db, kind="item", ref_key="Diesel")
    day = date(2026, 12, 17)
    paths = {
        mode: (await _store(db, base, dest, f"{mode}.pdf", mode, day))["record"]["path"]
        for mode in ("day", "month", "year", "flat")
    }
    assert "/diesel/2026/12/17/" in paths["day"]
    assert "/diesel/2026/12/" in paths["month"] and "/17/" not in paths["month"]
    assert "/diesel/2026/" in paths["year"] and "/2026/12/" not in paths["year"]
    assert paths["flat"].startswith("records/items/diesel/") and "/2026/" not in paths["flat"]
    for rel in paths.values():
        assert (base / Path(*rel.split("/"))).is_file()


@pytest.mark.asyncio
async def test_invalid_grouping_rejected(tmp_path: Path) -> None:
    db = _db()
    base = tmp_path / "attachments"
    dest = await resolve_record_destination(db, kind="item", ref_key="Diesel")
    with pytest.raises(ValueError):
        await _store(db, base, dest, "x.pdf", "weekly", date(2026, 1, 1))


@pytest.mark.asyncio
async def test_periods_and_grouping_filter(tmp_path: Path) -> None:
    db = _db()
    base = tmp_path / "attachments"
    ensure_records_workspace(base)
    dest = await resolve_record_destination(db, kind="item", ref_key="Diesel")
    await _store(db, base, dest, "a.pdf", "day", date(2026, 12, 17))
    await _store(db, base, dest, "b.pdf", "month", date(2026, 12, 3))
    await _store(db, base, dest, "c.pdf", "year", date(2026, 12, 9))
    await _store(db, base, dest, "d.pdf", "flat", date(2026, 12, 9))
    # Legacy row (no grouping field) behaves as month.
    legacy = await _store(db, base, dest, "e.pdf", "month", date(2025, 4, 2))
    doc = next(d for d in db.receipt_files.documents if d["_id"] == legacy["id"])
    doc["record"].pop("grouping")

    periods = {
        (p["grouping"], p["period_key"]): p["file_count"]
        for p in await list_record_periods(db, kind="item", ref_key="Diesel")
    }
    assert periods == {
        ("day", "2026-12-17"): 1,
        ("month", "2026-12"): 1,
        ("month", "2025-04"): 1,
        ("year", "2026"): 1,
        ("flat", ""): 1,
    }

    async def names(**kw) -> set[str]:
        rows = await list_record_files(db, kind="item", ref_key="Diesel", **kw)
        return {r["original_filename"] for r in rows}

    assert await names(grouping="flat") == {"d.pdf"}
    assert await names(grouping="month") == {"b.pdf", "e.pdf"}
    # December 2026 folder holds month + day files, not the year file.
    assert await names(
        grouping="month,day", date_from=date(2026, 12, 1), date_to=date(2026, 12, 31)
    ) == {"a.pdf", "b.pdf"}
    with pytest.raises(ValueError):
        await names(grouping="weekly")


@pytest.mark.asyncio
async def test_move_and_refile_keep_grouping(tmp_path: Path) -> None:
    db = _db()
    base = tmp_path / "attachments"
    ensure_records_workspace(base)
    src = await resolve_record_destination(db, kind="item", ref_key="Diesel")
    dst = await resolve_record_destination(db, kind="item", ref_key="Tyres")
    flat = await _store(db, base, src, "f.pdf", "flat", date(2026, 12, 17))
    yearly = await _store(db, base, src, "y.pdf", "year", date(2026, 12, 17))
    await move_record_files(
        db, base, file_ids=[flat["id"], yearly["id"]], destination=dst,
        file_date=date(2025, 3, 1),
    )
    rows = {
        r["original_filename"]: r["record"]
        for r in await list_record_files(db, kind="item", ref_key="Tyres")
    }
    assert rows["f.pdf"]["grouping"] == "flat"
    assert "/tyres/" in rows["f.pdf"]["path"] and "/2025/" not in rows["f.pdf"]["path"]
    assert rows["y.pdf"]["grouping"] == "year"
    assert "/tyres/2025/" in rows["y.pdf"]["path"] and "/2025/03/" not in rows["y.pdf"]["path"]


@pytest.mark.asyncio
async def test_destinations_report_remembered_grouping(tmp_path: Path) -> None:
    db = _db()
    dest = await resolve_record_destination(db, kind="item", ref_key="Diesel")
    await remember_record_grouping(db, dest, "year")
    await remember_record_grouping(db, dest, "flat")  # last one wins
    payload = await list_record_destinations(db)
    assert payload["groupings"] == {"item:Diesel": "flat"}
    assert payload["default_grouping"] == "month"
