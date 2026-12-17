"""Smart scan: extraction, guided check, file types and the background queue.

OCR tests draw their own images and skip when Tesseract is not installed.
The real GCLA / Police / TANROADS photos are private and not in the repo:
set ``PROOF_SAMPLES_DIR`` to a folder holding them to run that check too.
"""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest

from app.chat_evidence import scan as scan_module
from app.chat_evidence.scan import (
    Candidates,
    Found,
    ScanResult,
    ScanUnavailable,
    _Page,
    _Word,
    _within_one_edit,
    check_scan,
    configure_tesseract,
    extract,
    merge_reads,
    plate_candidates,
    scan_file,
)


def _tesseract() -> bool:
    try:
        configure_tesseract()
    except ScanUnavailable:
        return False
    return True


needs_ocr = pytest.mark.skipif(not _tesseract(), reason="Tesseract not installed")


def _page(lines: list[str], confidence: float = 90.0) -> _Page:
    words = []
    for n, line in enumerate(lines):
        x = 0
        for tok in line.split():
            words.append(_Word(tok, x, n * 20, len(tok) * 8, 16, (1, 1, n)))
            x += len(tok) * 8 + 8
    return _Page(words, 800, max(20, len(lines) * 20), confidence, len(words))


# --------------------------------------------------------------- extraction


def test_extract_values_with_boxes():
    found, runs = extract(
        [
            _page(
                [
                    "Control Number 991680565353",
                    "Total Billed Amount 13,258.00 (TZS)",
                    "Payer T908 EQC",
                    "TIN 123-456-789",
                    "Invoice BIL002P-26-015940",
                ]
            )
        ]
    )
    kinds = {(f.kind, f.value) for f in found}
    assert ("control_no", "991680565353") in kinds
    assert ("amount", 13258.0) in kinds
    assert ("truck", "T908EQC") in kinds
    assert ("tin", "123456789") in kinds
    assert ("invoice_no", "BIL002P-26-015940") in kinds
    control = next(f for f in found if f.kind == "control_no")
    assert control.box is not None and all(0 <= v <= 1 for v in control.box)
    assert "991680565353" in runs


def test_split_digits_and_plain_labelled_amount():
    found, _ = extract([_page(["Reference Number 991 680 565 353", "AMOUNT: 30000", "DATE 2026"])])
    kinds = {(f.kind, f.value) for f in found}
    assert ("control_no", "991680565353") in kinds
    assert ("amount", 30000.0) in kinds
    assert ("amount", 2026.0) not in kinds


def test_plate_repair_and_false_plates():
    assert plate_candidates("T9O8EQC") == [("T908EQC", 1)]
    assert plate_candidates("1676EAQ") == [("T676EAQ", 1)]
    assert plate_candidates("1000USD") == []  # "10.00 USD"
    assert plate_candidates("T000ABC") == []
    assert plate_candidates("TS5OEQC") == []  # two repairs is too many
    found, _ = extract([_page(["bill kdv390l weighbridge"])])
    assert ("truck", "KDV390L") in {(f.kind, f.value) for f in found}


def test_box_maps_back_through_crop_and_turn():
    page = _page(["x"])
    page.crop, page.turn = (0.5, 0.0, 1.0, 1.0), 0
    assert page.to_original([0.0, 0.0, 1.0, 1.0]) == [0.5, 0.0, 0.5, 1.0]
    page.crop, page.turn = (0.0, 0.0, 1.0, 1.0), 90
    # Top-left corner of a page turned 90° clockwise is the bottom-left of the original.
    x, y, w, h = page.to_original([0.0, 0.0, 0.1, 0.2])
    assert (x, round(y, 4), w, h) == (0.0, 0.9, 0.2, 0.1)


def test_extra_reads_keep_amounts_only_when_labelled_or_repeated():
    best = _page(["Control 991680565353"])
    noisy = _page(["misc 47,000", "Total 13,258.00"])
    noisy2 = _page(["misc 52,000"])
    found, _ = merge_reads([best, noisy, noisy2])
    amounts = {f.value for f in found if f.kind == "amount"}
    assert amounts == {13258.0}


# ------------------------------------------------------------- guided check


def _cands() -> Candidates:
    c = Candidates()
    c.add(amount=13258, controls=["991680565353"])
    c.add(amount=1077800, controls=["994380760703"])
    c.add(amount=300000, trucks=["T521EEQ"])
    c.add(amount=15000, trucks=["T808EQC"])
    c.add(amount=18000)
    return c


def test_control_number_one_digit_off_is_accepted():
    scan = {"control_nos": [], "digit_runs": ["997680565353"], "outcome": "unclear"}
    out = check_scan(scan, _cands())
    assert out["control_nos"] == [
        {"value": "991680565353", "read": "997680565353", "fixed": True}
    ]
    assert out["matched"] and out["outcome"] == "read" and not out["needs_you"]


def test_exact_read_is_never_bent_onto_another_candidate():
    c = _cands()
    c.add(amount=1, trucks=["T908EQC"])
    out = check_scan({"trucks": ["T908EQC", "T808EQC"]}, c)
    assert [t["value"] for t in out["trucks"]] == ["T808EQC", "T908EQC"]
    assert all(not t["fixed"] for t in out["trucks"])
    out = check_scan({"trucks": ["T908EQC"]}, c)
    assert [t["value"] for t in out["trucks"]] == ["T908EQC"]


def test_amount_one_off_only_for_the_bill_of_a_matched_control():
    # 93,258 read for 13,258: accepted because the control number agreed.
    scan = {"control_nos": ["991680565353"], "amounts": [93258.0], "digit_runs": ["#93258"]}
    out = check_scan(scan, _cands())
    assert out["amounts"] == [{"value": 13258.0, "read": "93258", "fixed": True}]
    # Same misread with no control number: no amount.
    out = check_scan({"amounts": [93258.0], "digit_runs": ["#93258"]}, _cands())
    assert out["amounts"] == [] and not out["matched"]
    # A truck ties no amount: a 15,000 parking slip is not the 300,000 mileage.
    out = check_scan({"trucks": ["T521EEQ"], "amounts": [30000.0], "digit_runs": ["#30000"]}, _cands())
    assert out["amounts"] == []


def test_unread_and_unclear_files_are_left_to_the_desk():
    out = check_scan({"outcome": "not_read"}, _cands())
    assert out["needs_you"] and out["note"] == "Not read: check by hand"
    out = check_scan({"outcome": "unclear", "amounts": [47000.0]}, _cands())
    assert out["needs_you"] and out["note"] == "Unclear: check by hand"


def test_within_one_edit():
    assert _within_one_edit("13258", "93258")
    assert _within_one_edit("13258", "3258328")  # a digit lost inside noise
    assert not _within_one_edit("13258", "47000")
    assert not _within_one_edit("500", "600")  # short numbers must be exact


def test_outcome_rules():
    assert ScanResult(engine="none", error="x").outcome() == "failed"
    assert ScanResult(engine="tesseract", confidence=90).outcome() == "not_read"
    low = ScanResult(engine="tesseract", confidence=30, found=[Found("amount", 1000.0, "1,000")])
    assert low.outcome() == "unclear"
    good = ScanResult(engine="tesseract", confidence=80, found=[Found("amount", 1000.0, "1,000")])
    assert good.outcome() == "read"


# --------------------------------------------------------------- file types


def _font(size: int):
    from PIL import ImageFont

    for name in ("arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _screenshot(lines: list[str], *, width: int = 900) -> bytes:
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (width, 60 + 44 * len(lines)), "white")
    draw = ImageDraw.Draw(img)
    for i, line in enumerate(lines):
        draw.text((30, 30 + 44 * i), line, fill="black", font=_font(28))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@needs_ocr
def test_screenshot_is_read():
    content = _screenshot(
        ["TANZANIA POLICE FORCE", "Payer T908EQC", "Control Number 9910851894253",
         "BILLED AMOUNT TZS 60,000.00"]
    )
    result = scan_file(content, ".png")
    doc = result.to_doc()
    assert result.engine == "tesseract"
    assert "9910851894253" in doc["control_nos"]
    assert 60000.0 in doc["amounts"]
    assert "T908EQC" in doc["trucks"]
    assert doc["outcome"] == "read"


@needs_ocr
def test_blank_image_is_left_to_the_desk():
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (400, 300), (120, 160, 90)).save(buf, format="JPEG")
    doc = scan_file(buf.getvalue(), "jpg").to_doc()
    assert doc["outcome"] == "not_read"


def test_pdf_with_text_layer_is_not_ocrd(monkeypatch):
    import fitz

    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "Government Bill", fontsize=12)
    page.insert_text((72, 100), "Control Number: 991680565353", fontsize=12)
    page.insert_text((72, 128), "Total Billed Amount: 13,258.00 TZS for T607EDD", fontsize=12)
    content = pdf.tobytes()

    def boom(*_a, **_k):
        raise AssertionError("OCR must not run on a PDF with a text layer")

    monkeypatch.setattr(scan_module, "_ocr_page", boom)
    monkeypatch.setattr(scan_module, "configure_tesseract", boom)
    result = scan_file(content, "pdf")
    doc = result.to_doc()
    assert result.engine == "pdf-text"
    assert doc["control_nos"] == ["991680565353"]
    assert 13258.0 in doc["amounts"] and doc["trucks"] == ["T607EDD"]
    box = next(f for f in result.found if f.kind == "control_no").box
    assert box is not None and 0 < box[0] < 1


def test_excel_attachment_rows_and_sums():
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["Truck", "Days", "Price (TZS)"])
    ws.append(["T633EQD", 3, 30000])
    ws.append(["T239ELV", 2, 20000])
    buf = io.BytesIO()
    wb.save(buf)
    result = scan_file(buf.getvalue(), ".xlsx")
    sheet = result.sheet["sheets"][0]
    assert result.engine == "xlsx"
    assert sheet["rows"] == 2
    assert sheet["sums"] == {"Days": 5.0, "Price (TZS)": 50000.0}
    assert set(result.to_doc()["trucks"]) == {"T633EQD", "T239ELV"}


def test_broken_file_does_not_raise():
    doc = scan_file(b"not an image", "jpg").to_doc()
    assert doc["outcome"] == "failed"


# ------------------------------------------------- private real samples


SAMPLES = os.environ.get("PROOF_SAMPLES_DIR")


@needs_ocr
@pytest.mark.skipif(not SAMPLES, reason="set PROOF_SAMPLES_DIR to the sample photos")
@pytest.mark.parametrize(
    ("name", "control", "amount", "truck"),
    [
        ("IMG-20261215-WA0117.jpg", "994380760703", 1_077_800, None),  # GCLA screenshot
        ("IMG-20261215-WA0059.jpg", "9910851894253", 60_000, "T908EQC"),  # Police app
        ("IMG-20261216-WA0023.jpg", "991680565353", None, None),  # TANROADS photo
    ],
)
def test_real_samples(name, control, amount, truck):
    content = (Path(SAMPLES) / name).read_bytes()
    doc = scan_file(content, "jpg").to_doc()
    c = Candidates()
    c.add(amount=amount or 13258, controls=[control], trucks=[truck] if truck else [])
    out = check_scan(doc, c)
    assert [x["value"] for x in out["control_nos"]] == [control]
    if amount:
        assert [x["value"] for x in out["amounts"]] == [float(amount)]
    if truck:
        assert [x["value"] for x in out["trucks"]] == [truck]
