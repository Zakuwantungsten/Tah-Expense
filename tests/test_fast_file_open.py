"""Viewer fast-open: swarm Range download + local file archive."""

from __future__ import annotations

import asyncio
import hashlib
from types import SimpleNamespace

import pytest

import tahmeed.services.chunked_transfer as ct
import tahmeed.services.receipt_file_cache as fc


class RangeServer:
    """Serves one file; records every Range request."""

    def __init__(self, data: bytes, *, ranges: bool = True) -> None:
        self.data = data
        self.ranges = ranges
        self.calls: list[tuple[int, int]] = []
        self.in_flight = 0
        self.peak = 0

    async def get_range(self, path: str, start: int, end: int):
        self.calls.append((start, end))
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        await asyncio.sleep(0.01)
        self.in_flight -= 1
        hdr = {"content-type": "application/pdf",
               "content-disposition": 'inline; filename="a.pdf"'}
        if not self.ranges:
            return SimpleNamespace(status_code=200, content=self.data, headers=hdr)
        end = min(end, len(self.data) - 1)
        hdr["content-range"] = f"bytes {start}-{end}/{len(self.data)}"
        return SimpleNamespace(status_code=206, content=self.data[start : end + 1], headers=hdr)


@pytest.fixture
def server(monkeypatch):
    srv = RangeServer(bytes(range(256)) * 12_000)  # ~3 MB
    monkeypatch.setattr(ct, "_get_range", srv.get_range)
    return srv


def test_swarm_plan_splits_and_covers() -> None:
    assert ct.swarm_plan(0) == []
    assert ct.swarm_plan(1000) == [(0, 999)]  # small file: one request
    total = 3_072_000
    plan = ct.swarm_plan(total)
    assert plan[0][0] == 0 and plan[-1][1] == total - 1
    assert all(b + 1 == c for (_, b), (c, _) in zip(plan, plan[1:]))
    assert len(plan) == ct.SWARM_CONNECTIONS


def test_swarm_requests_every_piece_at_once(server) -> None:
    got: list[int] = []
    body, head = asyncio.run(
        ct.download_segmented("x", size_hint=len(server.data), on_bytes=got.append)
    )
    assert body == server.data
    assert sum(got) == len(server.data)
    assert head["content-type"] == "application/pdf"
    # No probe first: all pieces were on the wire together.
    assert server.peak == len(ct.swarm_plan(len(server.data)))
    assert server.calls[0][0] == 0 and len(server.calls) == server.peak


def test_wrong_size_hint_falls_back(server) -> None:
    body, _ = asyncio.run(ct.download_segmented("x", size_hint=len(server.data) + 5))
    assert body == server.data


def test_server_without_ranges_falls_back(monkeypatch) -> None:
    srv = RangeServer(b"abc" * 200_000, ranges=False)
    monkeypatch.setattr(ct, "_get_range", srv.get_range)
    body, _ = asyncio.run(ct.download_segmented("x", size_hint=len(srv.data)))
    assert body == srv.data


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(fc, "cache_root", lambda: tmp_path / "file_cache")
    fc._inflight.clear()
    calls = {"n": 0}
    data = b"%PDF-1.4 receipt " * 1000

    async def fake_fetch(fid, *, on_bytes=None, should_cancel=None, size_hint=0):
        calls["n"] += 1
        await asyncio.sleep(0.01)
        return data, {"content_type": "application/pdf", "filename": "r.pdf"}

    import tahmeed.services.receipt_chase_service as rcs

    monkeypatch.setattr(rcs, "fetch_receipt_file_bytes", fake_fetch)
    return SimpleNamespace(calls=calls, data=data, sha=hashlib.sha256(data).hexdigest())


def test_second_open_comes_from_this_pc(cache) -> None:
    b1, h1 = asyncio.run(fc.get_receipt_file("abc123", sha256_hint=cache.sha))
    b2, h2 = asyncio.run(fc.get_receipt_file("abc123", sha256_hint=cache.sha))
    assert b1 == b2 == cache.data
    assert cache.calls["n"] == 1
    assert h2["cached"] == "1" and h2["filename"] == "r.pdf"


def test_damaged_copy_is_refetched(cache) -> None:
    asyncio.run(fc.get_receipt_file("abc123"))
    (fc.cache_root() / "abc123.bin").write_bytes(b"x" * len(cache.data))
    body, head = asyncio.run(fc.get_receipt_file("abc123"))
    assert body == cache.data and "cached" not in head
    assert cache.calls["n"] == 2


def test_hash_mismatch_is_shown_but_not_archived(cache) -> None:
    asyncio.run(fc.get_receipt_file("abc123", sha256_hint="0" * 64))
    assert not fc.is_cached("abc123")


def test_concurrent_opens_share_one_download(cache) -> None:
    async def both():
        return await asyncio.gather(
            fc.get_receipt_file("abc123"), fc.get_receipt_file("abc123")
        )

    asyncio.run(both())
    assert cache.calls["n"] == 1


def test_eviction_removes_oldest_first(cache) -> None:
    import os
    import time

    for i, fid in enumerate(("old", "mid", "new")):
        asyncio.run(fc.get_receipt_file(fid))
        t = time.time() - 100 + i
        os.utime(fc.cache_root() / f"{fid}.bin", (t, t))
    fc.evict_to(len(cache.data) * 2)
    assert not fc.is_cached("old")
    assert fc.is_cached("mid") and fc.is_cached("new")
    fc.clear_cache()
    assert not fc.is_cached("new")


def test_unsafe_ids_never_touch_disk(cache) -> None:
    assert fc._paths("../../etc") is None
