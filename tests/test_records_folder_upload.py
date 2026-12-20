"""Records folder upload — scan, batch plan and find-or-create folders."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tahmeed.services import records_folder_upload as rfu
from tahmeed.services.records_folder_upload import (
    FolderResolver,
    folder_slug,
    plan_batches,
    scan_tree,
)


def _touch(path: Path, data: bytes = b"x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "sorted_docs"
    _touch(root / "log.csv")
    _touch(root / "Delivery Notes" / "Maersk" / "a.pdf", b"aaa")
    _touch(root / "Delivery Notes" / "Maersk" / "b.pdf", b"bb")
    _touch(root / "Delivery Notes" / "cover.pdf")
    _touch(root / "Delivery Notes" / "Thumbs.db")
    _touch(root / "Bank  -  Cheques" / "x.jpg")
    (root / "Empty").mkdir()
    return root


def test_scan_keeps_structure_and_skips_housekeeping(tmp_path: Path) -> None:
    res = scan_tree(_tree(tmp_path))
    rels = [d.rel for d in res.dirs]
    assert rels == [
        (),
        ("Bank  -  Cheques",),
        ("Delivery Notes",),
        ("Delivery Notes", "Maersk"),
        ("Empty",),
    ]
    by_rel = {d.rel: d for d in res.dirs}
    assert [Path(p).name for p in by_rel[("Delivery Notes",)].files] == ["cover.pdf"]
    assert by_rel[("Delivery Notes",)].has_subdirs
    assert by_rel[("Delivery Notes", "Maersk")].size == 5
    assert res.file_count == 5  # csv kept, Thumbs.db skipped
    assert by_rel[("Empty",)].files == []


def test_plan_parents_first_empty_folders_and_batching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rfu, "BATCH_MAX_FILES", 2)
    res = scan_tree(_tree(tmp_path))
    picks = [((res.name,) + d.rel, d.files, True) for d in res.dirs]
    plan = plan_batches(picks, loose_files=[str(tmp_path / "loose.pdf")])
    assert plan.folders[0] == ("sorted_docs",)
    assert ("sorted_docs", "Bank - Cheques") in plan.folders  # label cleaned
    assert ("sorted_docs", "Empty") in plan.folders
    assert plan.folders.index(("sorted_docs", "Delivery Notes")) < plan.folders.index(
        ("sorted_docs", "Delivery Notes", "Maersk")
    )
    assert plan.batches[0].rel == ()  # loose files into the target itself
    maersk = [b for b in plan.batches if b.rel[-1:] == ("Maersk",)]
    assert [len(b.paths) for b in maersk] == [2]
    assert plan.file_count == 6


def test_plan_size_split(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rfu, "BATCH_MAX_BYTES", 4)
    files = []
    for i in range(3):
        p = tmp_path / f"f{i}.pdf"
        _touch(p, b"abc")
        files.append(str(p))
    plan = plan_batches([(("A",), files, True)])
    assert [len(b.paths) for b in plan.batches] == [1, 1, 1]


def test_slug_matches_server() -> None:
    # Same answers as backend/app/receipt_records_ops.record_slug.
    assert folder_slug("Bank - Cheques & Payment Orders") == "bank-cheques-payment-orders"
    assert folder_slug("I&m Bank") == "i-m-bank"
    assert folder_slug("Government Receipts (GePG)") == "government-receipts-gepg"
    assert folder_slug("  ") == "untitled"
    assert folder_slug("x" * 100) == "x" * 80


def test_resolver_reuses_existing_and_creates_missing() -> None:
    existing = [{"id": "T", "parent_id": "", "slug": "target", "label": "Target"},
                {"id": "D", "parent_id": "T", "slug": "delivery-notes", "label": "Delivery Notes"}]
    made: list[tuple[str, str | None]] = []

    async def create(label: str, parent: str | None) -> dict:
        made.append((label, parent))
        return {"id": f"new{len(made)}"}

    async def relist() -> list[dict]:
        return existing

    async def run() -> None:
        r = FolderResolver(existing, create=create, relist=relist)
        assert await r.ensure("T", ()) == "T"
        assert await r.ensure("T", ("Delivery Notes",)) == "D"
        leaf = await r.ensure("T", ("Delivery Notes", "Maersk"))
        assert leaf == "new1"
        assert await r.ensure("T", ("Delivery Notes", "Maersk")) == "new1"
        assert made == [("Maersk", "D")]
        assert r.created == 1

    asyncio.run(run())


def test_resolver_recovers_from_exists_race() -> None:
    folders: list[dict] = []

    async def create(label: str, parent: str | None) -> dict:
        folders.append({"id": "X", "parent_id": "", "slug": folder_slug(label)})
        raise RuntimeError(f"A custom folder named “{label}” already exists here")

    async def relist() -> list[dict]:
        return folders

    async def run() -> None:
        r = FolderResolver([], create=create, relist=relist)
        assert await r.ensure(None, ("Fuel LPOs",)) == "X"

    asyncio.run(run())


# ── Upload window (offscreen Qt) ─────────────────────────────────────────


def _dialog(tmp_path: Path, **kw):
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from tahmeed.ui.widgets.records_upload_dialog import RecordsUploadDialog

    scan = scan_tree(_tree(tmp_path))
    args = dict(target_label="Target", target_is_top=False, scans=[scan], loose_files=[])
    args.update(kw)
    return RecordsUploadDialog(None, **args)


def test_dialog_plan_untick_and_own_files(tmp_path: Path) -> None:
    from PySide6.QtCore import Qt

    dlg = _dialog(tmp_path)
    plan = dlg.plan()
    assert plan.file_count == 5
    assert ("sorted_docs",) in plan.folders
    assert dlg.grouping == "flat"
    # Untick Maersk → its files and folder drop out; parent stays (partial).
    dlg._items[(0, ("Delivery Notes", "Maersk"))].setCheckState(0, Qt.Unchecked)
    plan = dlg.plan()
    assert ("sorted_docs", "Delivery Notes", "Maersk") not in plan.folders
    assert ("sorted_docs", "Delivery Notes") in plan.folders
    assert plan.file_count == 3
    # Untick the "Files in Delivery Notes" row → cover.pdf drops out.
    dlg._own[(0, ("Delivery Notes",))].setCheckState(0, Qt.Unchecked)
    assert dlg.plan().file_count == 2


def test_dialog_without_top_folder_puts_contents_in_target(tmp_path: Path) -> None:
    dlg = _dialog(tmp_path)
    dlg._keep_top.setChecked(False)
    plan = dlg.plan()
    assert ("Delivery Notes",) in plan.folders
    assert all(rel[:1] != ("sorted_docs",) for rel in plan.folders)
    root_batch = [b for b in plan.batches if b.rel == ()]
    assert [Path(p).name for p in root_batch[0].paths] == ["log.csv"]


def test_dialog_top_level_blocks_loose_files(tmp_path: Path) -> None:
    loose = tmp_path / "one.pdf"
    _touch(loose)
    dlg = _dialog(tmp_path, target_is_top=True, loose_files=[str(loose)])
    dlg._keep_top.setChecked(False)  # forced on at top level
    assert dlg.plan().folders[0] == ("sorted_docs",)
    dlg._update_summary()
    assert not dlg._ok.isEnabled()


# ── Filing runs one request per API worker ───────────────────────────────


def test_finalize_runs_one_group_per_server_worker(monkeypatch) -> None:
    from tahmeed.services import receipt_records_service as rrs

    monkeypatch.setattr(rrs, "FINALIZE_MAX_FILES", 1)
    live = 0
    peak = 0
    calls: list[str] = []

    class FakeUploader:
        server_workers = 5

        async def discard_all(self) -> None:
            calls.append("discard")

    async def request(method, path, **kw):
        nonlocal live, peak
        live += 1
        peak = max(peak, live)
        await asyncio.sleep(0.01)
        live -= 1
        ids = kw["data"]["upload_ids"]
        return {"files": [{"id": f"f-{ids}"}], "destination": {"label": "X"}}

    monkeypatch.setattr(rrs.api_client, "request", request)
    staged = rrs.StagedRecords(
        paths=[f"p{i}" for i in range(12)],
        sizes=[1] * 12,
        upload_ids=[f"u{i}" for i in range(12)],
        uploader=FakeUploader(),
        progress=None,
    )
    out = asyncio.run(rrs.finalize_record_files(staged, kind="custom", folder_id="F"))
    assert out["total"] == 12
    assert peak == 5  # = workers the server reported (default is 3)
    assert calls == []
    assert rrs.finalize_parallel(object()) == rrs.FINALIZE_CONCURRENCY


def test_finalize_failure_rolls_back_everything(monkeypatch) -> None:
    from tahmeed.services import receipt_records_service as rrs

    monkeypatch.setattr(rrs, "FINALIZE_MAX_FILES", 1)
    discarded: list[list[str]] = []
    calls: list[str] = []

    class FakeUploader:
        server_workers = 0

        async def discard_all(self) -> None:
            calls.append("discard")

    async def request(method, path, **kw):
        if kw["data"]["upload_ids"].count("u2"):
            raise RuntimeError("disk full")
        return {"files": [{"id": "saved"}]}

    async def discard_batch(ids):
        discarded.append(list(ids))
        return {}

    monkeypatch.setattr(rrs.api_client, "request", request)
    monkeypatch.setattr(rrs, "discard_record_upload_batch", discard_batch)
    staged = rrs.StagedRecords(
        paths=["a", "b", "c"], sizes=[1, 1, 1], upload_ids=["u0", "u1", "u2"],
        uploader=FakeUploader(), progress=None,
    )
    with pytest.raises(RuntimeError):
        asyncio.run(rrs.finalize_record_files(staged, kind="custom", folder_id="F"))
    assert calls == ["discard"]
    assert discarded and set(discarded[0]) == {"saved"}
