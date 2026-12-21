"""Chunked (IDM-style) receipt uploads: staging routes + assembly."""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient

from app import chunked_upload_ops as ops
from app.config import Settings
from app.dependencies import current_user
from app.main import create_app


class _Settings:
    async def find_one(self, _query: dict) -> None:
        return None


def _app(tmp_path: Path, user: dict):
    settings = Settings(
        mongodb_uri="mongodb://localhost:27017",
        jwt_secret="a-test-secret-that-is-definitely-32-characters",
        attachments_directory=tmp_path / "att",
        backup_s3_bucket="",
    )
    database = SimpleNamespace(db=SimpleNamespace(system_settings=_Settings()))
    app = create_app(settings=settings, database=database)
    app.dependency_overrides[current_user] = lambda: user
    return app


def _user(role: str = "cashier") -> dict:
    return {"_id": ObjectId(), "username": "desk", "role": role}


@pytest.fixture
def small_chunks(monkeypatch):
    monkeypatch.setattr(ops, "CHUNK_SIZE", 4)


def test_chunks_out_of_order_assemble_exact_bytes(tmp_path: Path, small_chunks) -> None:
    user = _user()
    payload = b"%PDF-1.4 hello world"  # 20 bytes -> 5 chunks of 4
    with TestClient(_app(tmp_path, user)) as client:
        created = client.post(
            "/v1/receipts/uploads", json={"filename": "r.pdf", "size": len(payload)}
        )
        assert created.status_code == 201, created.text
        body = created.json()
        uid = body["upload_id"]
        assert body["chunk_count"] == 5
        for index in [4, 0, 2, 1, 3]:
            part = payload[index * 4 : index * 4 + 4]
            res = client.put(f"/v1/receipts/uploads/{uid}/chunks/{index}", content=part)
            assert res.status_code == 200, res.text
        status = client.get(f"/v1/receipts/uploads/{uid}").json()
        assert status["complete"] is True
        assert status["received"] == [0, 1, 2, 3, 4]

    base = tmp_path / "att"
    got = ops.read_completed_uploads(base, [uid], owner=str(user["_id"]))
    assert got == [("r.pdf", payload)]
    assert ops.discard_sessions(base, [uid], owner=str(user["_id"])) == 1
    assert not (ops.chunked_root(base) / uid).exists()


def test_wrong_length_chunk_rejected_and_not_marked(tmp_path: Path, small_chunks) -> None:
    user = _user()
    with TestClient(_app(tmp_path, user)) as client:
        uid = client.post(
            "/v1/receipts/uploads", json={"filename": "a.pdf", "size": 10}
        ).json()["upload_id"]
        short = client.put(f"/v1/receipts/uploads/{uid}/chunks/0", content=b"ab")
        assert short.status_code == 422
        assert short.json()["error"]["code"] == "bad_chunk_length"
        long = client.put(f"/v1/receipts/uploads/{uid}/chunks/2", content=b"abcd")
        assert long.status_code == 422  # last chunk is only 2 bytes
        out_of_range = client.put(f"/v1/receipts/uploads/{uid}/chunks/3", content=b"x")
        assert out_of_range.status_code == 422
        assert client.get(f"/v1/receipts/uploads/{uid}").json()["received"] == []


def test_incomplete_upload_cannot_be_consumed(tmp_path: Path, small_chunks) -> None:
    user = _user()
    with TestClient(_app(tmp_path, user)) as client:
        uid = client.post(
            "/v1/receipts/uploads", json={"filename": "a.pdf", "size": 8}
        ).json()["upload_id"]
        client.put(f"/v1/receipts/uploads/{uid}/chunks/0", content=b"%PDF")
    with pytest.raises(ops.ChunkedUploadError) as info:
        ops.read_completed_uploads(tmp_path / "att", [uid], owner=str(user["_id"]))
    assert info.value.code == "upload_incomplete"
    assert (ops.chunked_root(tmp_path / "att") / uid).is_dir()  # kept for resume


def test_other_user_cannot_touch_session(tmp_path: Path, small_chunks) -> None:
    owner = _user()
    with TestClient(_app(tmp_path, owner)) as client:
        uid = client.post(
            "/v1/receipts/uploads", json={"filename": "a.pdf", "size": 4}
        ).json()["upload_id"]
    with TestClient(_app(tmp_path, _user())) as client:
        res = client.put(f"/v1/receipts/uploads/{uid}/chunks/0", content=b"%PDF")
        assert res.status_code == 404
        assert client.get(f"/v1/receipts/uploads/{uid}").status_code == 404


def test_bad_upload_id_is_404_not_path_traversal(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path, _user())) as client:
        res = client.get("/v1/receipts/uploads/..%2F..%2Fetc")
        assert res.status_code == 404


def test_no_size_cap_on_session(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(ops, "DISK_HEADROOM_BYTES", 0)
    big = 2 * 1024 * 1024 * 1024  # 2 GiB, sparse on disk
    monkeypatch.setattr(
        ops.shutil, "disk_usage", lambda _p: SimpleNamespace(free=big * 2)
    )
    with TestClient(_app(tmp_path, _user())) as client:
        res = client.post("/v1/receipts/uploads", json={"filename": "huge.pdf", "size": big})
        assert res.status_code == 201, res.text
        assert res.json()["chunk_count"] == big // ops.CHUNK_SIZE


def test_disk_full_refused(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        ops.shutil, "disk_usage", lambda _p: SimpleNamespace(free=10 * 1024 * 1024)
    )
    with TestClient(_app(tmp_path, _user())) as client:
        res = client.post("/v1/receipts/uploads", json={"filename": "a.pdf", "size": 1024})
        assert res.status_code == 507
        assert res.json()["error"]["code"] == "disk_full"


def test_stale_sessions_swept(tmp_path: Path) -> None:
    base = tmp_path / "att"
    made = ops.create_session(base, filename="a.pdf", size=4, owner="u")
    folder = ops.chunked_root(base) / made["upload_id"]
    old = time.time() - ops.SESSION_TTL_SECONDS - 60
    os.utime(folder, (old, old))
    assert ops.sweep_stale_sessions(base) == 1
    assert not folder.exists()


def test_parse_upload_ids_forms() -> None:
    assert ops.parse_upload_ids('["a", " b "]') == ["a", "b"]
    assert ops.parse_upload_ids("a, b,,") == ["a", "b"]
    assert ops.parse_upload_ids("") == []
    with pytest.raises(ops.ChunkedUploadError):
        ops.parse_upload_ids("[not json")


def _stage(client: TestClient, name: str, payload: bytes) -> str:
    uid = client.post(
        "/v1/receipts/uploads", json={"filename": name, "size": len(payload)}
    ).json()["upload_id"]
    step = ops.CHUNK_SIZE
    for i in range(0, len(payload), step):
        res = client.put(
            f"/v1/receipts/uploads/{uid}/chunks/{i // step}", content=payload[i : i + step]
        )
        assert res.status_code == 200, res.text
    return uid


def test_park_endpoint_accepts_upload_ids(tmp_path: Path, small_chunks, monkeypatch) -> None:
    from app import receipts_api

    captured: dict = {}

    async def fake_storage(_request) -> None:
        return None

    async def fake_owner(_db, *, explicit: str = "", user=None):
        return explicit, None

    async def fake_park(_db, _base, *, uploads, **_kw):
        captured["uploads"] = uploads
        return [{"id": "f1"}]

    async def fake_event(*_a, **_kw) -> None:
        return None

    monkeypatch.setattr(receipts_api, "_require_receipt_storage", fake_storage)
    monkeypatch.setattr(receipts_api, "resolve_intended_ownership", fake_owner)
    monkeypatch.setattr(receipts_api, "park_receipt_uploads", fake_park)
    monkeypatch.setattr(receipts_api, "record_operation_event", fake_event)

    user = _user()
    payload = b"%PDF-1.7 a larger receipt body"
    with TestClient(_app(tmp_path, user)) as client:
        uid = _stage(client, "big scan.pdf", payload)
        res = client.post(
            "/v1/receipts/files/upload",
            data={"ownership": "", "upload_ids": f'["{uid}"]'},
        )
        assert res.status_code == 201, res.text
    assert captured["uploads"] == [("big scan.pdf", payload)]
    assert not (ops.chunked_root(tmp_path / "att") / uid).exists()


def test_park_endpoint_rejects_incomplete_upload(tmp_path: Path, small_chunks, monkeypatch) -> None:
    from app import receipts_api

    async def fake_storage(_request) -> None:
        return None

    monkeypatch.setattr(receipts_api, "_require_receipt_storage", fake_storage)
    with TestClient(_app(tmp_path, _user())) as client:
        uid = client.post(
            "/v1/receipts/uploads", json={"filename": "a.pdf", "size": 9}
        ).json()["upload_id"]
        res = client.post("/v1/receipts/files/upload", data={"upload_ids": uid})
        assert res.status_code == 409
        assert res.json()["error"]["code"] == "upload_incomplete"


def _bundle(files: list[tuple[str, bytes]]) -> bytes:
    import json as _json

    manifest = _json.dumps(
        {"files": [{"name": n, "size": len(d)} for n, d in files]}
    ).encode()
    return (
        ops.BUNDLE_MAGIC
        + len(manifest).to_bytes(4, "big")
        + manifest
        + b"".join(d for _n, d in files)
    )


def test_bundle_stages_finished_sessions_in_order(tmp_path: Path, small_chunks) -> None:
    """Many small files in one request → consumable upload_ids, exact bytes."""
    base = tmp_path / "att"
    files = [("a.pdf", b"0123456789"), ("Ünïcode cover.jpg", b"xyz"), ("c.pdf", b"Q")]
    staged = ops.stage_bundle(base, ops.parse_bundle(_bundle(files)), owner="u")
    assert [s["filename"] for s in staged] == [n for n, _ in files]
    got = ops.read_completed_uploads(base, [s["upload_id"] for s in staged], owner="u")
    assert got == files


@pytest.mark.parametrize(
    "mutate",
    [
        lambda b: b[:-1],  # truncated
        lambda b: b + b"!",  # trailing bytes
        lambda b: b"NOPE" + b[4:],  # wrong magic
    ],
)
def test_bad_bundle_rejected(mutate) -> None:
    body = mutate(_bundle([("a.pdf", b"abc"), ("b.pdf", b"de")]))
    with pytest.raises(ops.ChunkedUploadError):
        ops.parse_bundle(body)


def test_bundle_failure_rolls_back_staged_files(tmp_path: Path, monkeypatch) -> None:
    base = tmp_path / "att"
    real = ops._write_durable

    def flaky(path, data):  # noqa: ANN001
        if data == b"2":
            raise OSError("disk went away")
        return real(path, data)

    monkeypatch.setattr(ops, "_write_durable", flaky)
    with pytest.raises(OSError):
        ops.stage_bundle(base, [("a.pdf", b"1"), ("b.pdf", b"2")], owner="u")
    root = ops.chunked_root(base)
    assert not root.exists() or not any(root.iterdir())


def test_bundle_many_files_parallel_write(tmp_path: Path) -> None:
    """A folder-sized bundle (more files than fsync threads) stays in order."""
    base = tmp_path / "att"
    files = [(f"f{i:03d}.pdf", f"%PDF-{i}".encode() * (i + 1)) for i in range(100)]
    staged = ops.stage_bundle(base, files, owner="u")
    ids = [s["upload_id"] for s in staged]
    assert ops.read_completed_uploads(base, ids, owner="u") == files


def test_bundle_endpoint_round_trip(tmp_path: Path) -> None:
    files = [("one.pdf", b"%PDF-1"), ("two.pdf", b"%PDF-22")]
    with TestClient(_app(tmp_path, _user())) as client:
        res = client.post(
            "/v1/receipts/uploads/bundle",
            content=_bundle(files),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert res.status_code == 201, res.text
        items = res.json()["items"]
        assert [i["filename"] for i in items] == ["one.pdf", "two.pdf"]
        bad = client.post("/v1/receipts/uploads/bundle", content=b"garbage")
        assert bad.status_code == 422
