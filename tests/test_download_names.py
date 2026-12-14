"""Downloaded files keep their real names (no storage id prefix)."""

from __future__ import annotations

import asyncio

from PySide6.QtWidgets import QApplication, QWidget

from tahmeed.services.download_names import display_name, free_path, unique_name

UUID = "fb3a7ddb0e2d4c1a9b8f7e6d5c4b3a21"


def test_display_name_strips_storage_prefix():
    assert display_name(f"{UUID}_T548DPB-TAHMEED.pdf") == "T548DPB-TAHMEED.pdf"
    assert display_name(f"records/custom/covernotes/2026/12/{UUID}_T1.pdf") == "T1.pdf"
    # 24-hex Mongo ids too; a real name that just starts with letters is kept.
    assert display_name("65f0c2a1b2c3d4e5f6a7b8c9_scan.pdf") == "scan.pdf"
    assert display_name("T702DXY-TAHMEED.pdf") == "T702DXY-TAHMEED.pdf"
    assert display_name("cafe_receipt.pdf") == "cafe_receipt.pdf"


def test_duplicates_get_windows_style_suffix():
    used: set[str] = set()
    assert unique_name("a/T1.pdf", used) == "a/T1.pdf"
    assert unique_name("a/t1.PDF", used) == "a/t1 (2).PDF"
    assert unique_name("a/T1.pdf", used) == "a/T1 (3).pdf"


def test_free_path_never_overwrites(tmp_path):
    (tmp_path / "T1.pdf").write_bytes(b"old")
    used: set[str] = set()
    assert free_path(tmp_path, "T1.pdf", used).name == "T1 (2).pdf"
    assert free_path(tmp_path, "T1.pdf", used).name == "T1 (3).pdf"


def test_paste_without_names_uses_server_filename(monkeypatch, tmp_path):
    from tahmeed.ui.widgets.receipt_download import download_files_with_progress

    QApplication.instance() or QApplication([])

    async def fetch(fid, *, on_bytes=None, should_cancel=None):
        on_bytes(3)
        return b"pdf", {"filename": f"{UUID}_Covernote {fid}.pdf"}

    ok, failed, cancelled = asyncio.run(
        download_files_with_progress(
            QWidget(), [{"file_id": "A"}, {"file_id": "B"}], tmp_path, fetch=fetch
        )
    )
    assert (ok, failed, cancelled) == (2, 0, False)
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "Covernote A.pdf",
        "Covernote B.pdf",
    ]
