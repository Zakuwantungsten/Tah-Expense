"""Unsaved Daily Register rows (local draft) read for Proof."""

from __future__ import annotations

import json
from datetime import date

from tahmeed.services import proof_drafts


def _draft(tmp_path, monkeypatch, rows: list[dict], day: str = "2026-12-16") -> None:
    monkeypatch.setattr(proof_drafts, "drafts_root", lambda: tmp_path)
    (tmp_path / f"u1_{day}_my.json").write_text(json.dumps({
        "schema_version": 5, "register_date": day, "new_rows": rows, "skipped_rows": []}), encoding="utf-8")


def _row(crid: str, n: int, cells: dict, **meta) -> dict:
    return {"client_row_id": crid, "cells": {str(k): v for k, v in cells.items()},
            "pending_meta": {"day_order": n, **meta}}


def test_reads_payments_money_in_and_back_dated_rows(tmp_path, monkeypatch) -> None:
    _draft(tmp_path, monkeypatch, [
        _row("a", 0, {1: "15 Dec", 3: "MILEAGE MBALA CONGO", 4: "T194 EQL", 7: "-300,000.00", 11: "SAID"}),
        _row("b", 1, {1: "9 Dec", 3: "DIESEL 100LTRS", 7: "(420,000)"}),
        _row("c", 2, {1: "15 Dec", 3: "DEDUCT", 7: "100,000"}),
        _row("d", 3, {7: "-25,658,572"}),                     # bottom total: no description
        _row("e", 4, {3: "SKIPPED", 7: "-1"}, skipped=True),
    ])
    rows = proof_drafts.unsaved_rows(date(2026, 12, 16))
    assert [r["client_row_id"] for r in rows] == ["a", "b", "c"]
    assert rows[0] == {"client_row_id": "a", "day": "2026-12-15", "sheet": "2026-12-16", "serial": 1,
                       "item": "", "description": "MILEAGE MBALA CONGO", "truck": "T194 EQL",
                       "amount": -300000.0, "approver": "SAID"}
    assert rows[1]["day"] == "2026-12-09" and rows[1]["amount"] == -420000.0
    assert rows[2]["amount"] == 100000.0


def test_short_dates_near_new_year_take_last_year() -> None:
    assert proof_drafts.parse_day("30 Dec", date(2027, 1, 2)) == date(2026, 12, 30)
    assert proof_drafts.parse_day("2 Jan", date(2027, 1, 2)) == date(2027, 1, 2)
