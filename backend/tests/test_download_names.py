"""ZIP packs name files by their real name, not the storage id prefix."""

from __future__ import annotations

from datetime import datetime, timezone

from app.attachment_ops import display_name, unique_name
from app.receipt_evidence import _pack_filename
from app.receipt_records_ops import _pack_arcname

UUID = "fb3a7ddb0e2d4c1a9b8f7e6d5c4b3a21"


def test_display_name_and_unique_name():
    assert display_name(f"{UUID}_T548DPB-TAHMEED.pdf") == "T548DPB-TAHMEED.pdf"
    assert display_name("cafe_receipt.pdf") == "cafe_receipt.pdf"
    used: set[str] = set()
    assert unique_name("x/T1.pdf", used) == "x/T1.pdf"
    assert unique_name("x/T1.pdf", used) == "x/T1 (2).pdf"


def test_records_pack_arcname_keeps_folder_drops_id():
    used: set[str] = set()
    doc = {
        "original_filename": "T548DPB-TAHMEED.pdf",
        "record": {"path": f"records/custom/covernotes/2026/12/{UUID}_T548DPB-TAHMEED.pdf"},
    }
    assert _pack_arcname(doc, used=used) == (
        "records/custom/covernotes/2026/12/T548DPB-TAHMEED.pdf"
    )
    # Same name again in the same folder → "(2)", not "__1".
    assert _pack_arcname(doc, used=used) == (
        "records/custom/covernotes/2026/12/T548DPB-TAHMEED (2).pdf"
    )


def test_records_pack_arcname_without_original_strips_prefix():
    doc = {"record": {"path": f"records/custom/x/{UUID}_scan.pdf"}}
    assert _pack_arcname(doc, used=set()) == "records/custom/x/scan.pdf"


def test_evidence_pack_filename_uses_real_name():
    tx = {
        "date": datetime(2026, 12, 14, tzinfo=timezone.utc),
        "amount": 50000,
        "ownership": "company",
    }
    name = _pack_filename(tx, UUID, f"{UUID}_T548DPB-TAHMEED.pdf")
    assert name == "2026-12-14_50000_company_T548DPB-TAHMEED.pdf"
    assert UUID not in name
