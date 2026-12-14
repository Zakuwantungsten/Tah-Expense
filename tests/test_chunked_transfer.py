"""Desktop chunked upload / segmented download (IDM-style) against a fake API."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import httpx
import pytest

from tahmeed.services import chunked_transfer as ct
from tahmeed.services.api_client import ApiClient


class FakeServer:
    """Minimal stand-in for the receipts chunked-upload + file-open routes."""

    def __init__(
        self, *, chunk_size: int = 1000, legacy: bool = False, bundles: bool = False
    ) -> None:
        self.chunk_size = chunk_size
        self.legacy = legacy
        self.bundles = bundles
        self.bundle_posts = 0
        self.sessions: dict[str, dict] = {}
        self.fail_once: set[tuple[str, int]] = set()
        self.chunk_puts = 0
        self.deleted: list[str] = []
        self.files: dict[str, bytes] = {}
        self.range_gets = 0
        self.max_inflight = 0
        self._inflight = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/receipts/uploads/bundle" and request.method == "POST":
            if not self.bundles:
                return httpx.Response(404, json={"detail": "Not Found"})
            self.bundle_posts += 1
            body = request.content
            head = len(b"TBND1\n")
            assert body.startswith(b"TBND1\n")
            mlen = int.from_bytes(body[head : head + 4], "big")
            manifest = json.loads(body[head + 4 : head + 4 + mlen])
            pos = head + 4 + mlen
            items = []
            for entry in manifest["files"]:
                uid = f"{len(self.sessions):032x}"
                data = body[pos : pos + entry["size"]]
                pos += entry["size"]
                self.sessions[uid] = {
                    "name": entry["name"],
                    "size": len(data),
                    "parts": {0: data},
                    "count": 1,
                }
                items.append({"upload_id": uid, "filename": entry["name"]})
            assert pos == len(body)
            return httpx.Response(201, json={"items": items})
        if path == "/v1/receipts/uploads" and request.method == "POST":
            if self.legacy:
                return httpx.Response(404, json={"detail": "Not Found"})
            body = json.loads(request.content)
            uid = f"{len(self.sessions):032x}"
            count = max(1, -(-body["size"] // self.chunk_size))
            self.sessions[uid] = {
                "name": body["filename"],
                "size": body["size"],
                "parts": {},
                "count": count,
            }
            return httpx.Response(
                201,
                json={
                    "upload_id": uid,
                    "chunk_size": self.chunk_size,
                    "chunk_count": count,
                },
            )
        m = re.fullmatch(r"/v1/receipts/uploads/(\w+)/chunks/(\d+)", path)
        if m and request.method == "PUT":
            uid, index = m.group(1), int(m.group(2))
            self.chunk_puts += 1
            assert request.headers["content-length"] == str(len(request.content))
            if (uid, index) in self.fail_once:
                self.fail_once.discard((uid, index))
                return httpx.Response(502, text="bad gateway")
            self.sessions[uid]["parts"][index] = request.content
            return httpx.Response(200, json={"index": index})
        m = re.fullmatch(r"/v1/receipts/uploads/(\w+)", path)
        if m and request.method == "DELETE":
            self.deleted.append(m.group(1))
            return httpx.Response(200, json={"discarded": True})
        m = re.fullmatch(r"/v1/receipts/files/(\w+)/open", path)
        if m:
            data = self.files[m.group(1)]
            rng = request.headers.get("range")
            if not rng:
                return httpx.Response(200, content=data)
            self.range_gets += 1
            start, end = (int(x) for x in rng.split("=", 1)[1].split("-"))
            end = min(end, len(data) - 1)
            return httpx.Response(
                206,
                content=data[start : end + 1],
                headers={
                    "content-range": f"bytes {start}-{end}/{len(data)}",
                    "content-type": "application/pdf",
                },
            )
        return httpx.Response(404, json={"detail": "Not Found"})

    def assembled(self, uid: str) -> bytes:
        sess = self.sessions[uid]
        assert sorted(sess["parts"]) == list(range(sess["count"]))
        return b"".join(sess["parts"][i] for i in range(sess["count"]))


@pytest.fixture
def server(monkeypatch) -> FakeServer:
    fake = FakeServer()
    client = ApiClient("https://api.test", transport=httpx.MockTransport(fake.handler))
    client.set_tokens({"access_token": "a", "refresh_token": "r"})
    monkeypatch.setattr(ct, "api_client", client)
    monkeypatch.setattr(ct, "_SLICE", 100)

    async def _no_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(ct, "_sleep", _no_sleep)
    return fake


def _write(tmp_path: Path, name: str, size: int) -> tuple[str, bytes]:
    data = bytes((i * 7) % 251 for i in range(size))
    path = tmp_path / name
    path.write_bytes(data)
    return str(path), data


def test_files_split_into_chunks_reassemble_exactly(tmp_path, server) -> None:
    a, a_bytes = _write(tmp_path, "big.pdf", 4321)  # 5 chunks
    b, b_bytes = _write(tmp_path, "small.jpg", 250)  # 1 chunk
    snaps: list[ct.TransferSnapshot] = []
    progress = ct.TransferProgress(
        bytes_total=4321 + 250, files_total=2, on_progress=snaps.append, min_interval=0
    )

    ids, _uploader = asyncio.run(ct.stage_files([a, b], progress=progress))

    assert ids is not None and len(ids) == 2
    assert server.assembled(ids[0]) == a_bytes
    assert server.assembled(ids[1]) == b_bytes
    # Progress moved in many small steps, not just 0 -> done.
    distinct = sorted({s.bytes_done for s in snaps})
    assert len(distinct) > 10
    assert snaps[-1].bytes_done == 4571
    assert snaps[-1].files_done == 2


def test_failed_chunk_is_retried_without_double_counting(tmp_path, server) -> None:
    a, a_bytes = _write(tmp_path, "scan.pdf", 3000)
    server.fail_once.add((f"{0:032x}", 1))
    progress = ct.TransferProgress(bytes_total=3000, files_total=1, min_interval=0)

    ids, _ = asyncio.run(ct.stage_files([a], progress=progress))

    assert server.assembled(ids[0]) == a_bytes
    assert server.chunk_puts == 4  # 3 chunks + 1 retry
    assert progress.bytes_done == 3000  # the failed attempt was taken back


def test_old_server_returns_none_for_multipart_fallback(tmp_path, server) -> None:
    server.legacy = True
    a, _ = _write(tmp_path, "a.pdf", 10)
    ids, uploader = asyncio.run(ct.stage_files([a], progress=None))
    assert ids is None
    assert uploader.supported is False


def test_cancel_discards_staged_sessions(tmp_path, server, monkeypatch) -> None:
    monkeypatch.setattr(ct, "BUNDLE_FILE_MAX", 0)  # force the chunk path
    a, _ = _write(tmp_path, "a.pdf", 5000)
    calls = {"n": 0}

    def should_cancel() -> bool:
        calls["n"] += 1
        return calls["n"] > 8

    with pytest.raises(InterruptedError):
        asyncio.run(ct.stage_files([a], progress=None, should_cancel=should_cancel))
    assert server.deleted == [f"{0:032x}"]


def test_connection_limit_is_respected(tmp_path, server, monkeypatch) -> None:
    active = {"now": 0, "peak": 0}
    real = ct.api_client.request

    async def tracking(method, path, **kw):
        if method == "PUT":
            active["now"] += 1
            active["peak"] = max(active["peak"], active["now"])
            try:
                await asyncio.sleep(0)
                return await real(method, path, **kw)
            finally:
                active["now"] -= 1
        return await real(method, path, **kw)

    monkeypatch.setattr(ct.api_client, "request", tracking)
    paths = [_write(tmp_path, f"f{i}.pdf", 2500)[0] for i in range(4)]
    ids, _ = asyncio.run(ct.stage_files(paths, progress=None, connections=3))
    assert len(ids) == 4
    assert 1 < active["peak"] <= 3


def test_segmented_download_reassembles_and_reports_bytes(server) -> None:
    data = bytes(range(256)) * 40  # 10240 bytes
    server.files["f1"] = data
    seen: list[int] = []
    body, head = asyncio.run(
        ct.download_segmented(
            "v1/receipts/files/f1/open", on_bytes=seen.append, segment=1000
        )
    )
    assert body == data
    assert head["content-length"] == str(len(data))
    assert server.range_gets == 11
    assert sum(seen) == len(data)


def test_format_transfer_progress_shows_speed_and_eta() -> None:
    snap = ct.TransferSnapshot(
        files_done=0,
        files_total=2,
        bytes_done=10 * 1024 * 1024,
        bytes_total=50 * 1024 * 1024,
        current="scan.pdf",
        rate_bps=4 * 1024 * 1024,
    )
    text = ct.format_transfer_progress(snap)
    assert "file 1 of 2 · scan.pdf" in text
    assert "10.0 MB of 50.0 MB" in text
    assert "4.0 MB/s" in text
    assert "about 10 s left" in text
    value, maximum = ct.progress_bar_values(snap)
    assert (value, maximum) == (10 * 1024, 50 * 1024)


def test_small_files_travel_in_bundles_big_files_in_chunks(
    tmp_path, server, monkeypatch
) -> None:
    """Many small files → few requests; order and bytes preserved."""
    server.bundles = True
    monkeypatch.setattr(ct, "BUNDLE_FILE_MAX", 3000)
    monkeypatch.setattr(ct, "BUNDLE_TARGET", 1000)
    smalls = [_write(tmp_path, f"cn-{i}.pdf", 300 + i) for i in range(10)]
    big, big_bytes = _write(tmp_path, "scan.pdf", 4321)
    files = [smalls[0], (big, big_bytes), *smalls[1:]]
    total = sum(len(d) for _p, d in files)
    snaps: list[ct.TransferSnapshot] = []
    progress = ct.TransferProgress(
        bytes_total=total, files_total=len(files), on_progress=snaps.append, min_interval=0
    )

    ids, _ = asyncio.run(ct.stage_files([p for p, _d in files], progress=progress))

    assert ids is not None and len(ids) == len(files)
    for uid, (_p, data) in zip(ids, files):
        assert server.assembled(uid) == data
    # 10 small files (~3 KB) at 1000-byte bundles → 4 bundle POSTs, not 20 requests.
    assert server.bundle_posts == 4
    # Big file still went chunked; payload bytes counted exactly (no header bytes).
    assert server.chunk_puts == 5
    assert progress.bytes_done == total
    assert snaps[-1].files_done == len(files)


def test_bundle_route_missing_falls_back_per_file(tmp_path, server) -> None:
    server.bundles = False  # API from before bundles
    paths = [_write(tmp_path, f"f{i}.pdf", 50)[0] for i in range(3)]
    ids, uploader = asyncio.run(ct.stage_files(paths, progress=None))
    assert ids is not None and len(ids) == 3
    assert uploader.bundles_supported is False
    assert server.chunk_puts == 3


def test_plan_bundles_respects_limits(monkeypatch) -> None:
    monkeypatch.setattr(ct, "BUNDLE_FILE_MAX", 100)
    monkeypatch.setattr(ct, "BUNDLE_TARGET", 250)
    monkeypatch.setattr(ct, "BUNDLE_MAX_FILES", 3)
    bundles, big = ct.plan_bundles([100, 100, 100, 500, 10, 10, 10, 10])
    assert big == [3]
    assert bundles == [[0, 1], [2, 4, 5], [6, 7]]
