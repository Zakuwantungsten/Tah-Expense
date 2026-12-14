"""Receipt disk capacity text shows small usage on very large disks."""

from __future__ import annotations

from tahmeed.ui.widgets.windows_drive_tiles import capacity_text, format_size

GB = 1024**3
TB = 1024**4


def test_tb_has_two_decimals_so_gb_usage_is_visible():
    total = int(1.82 * TB)
    free = total - 4 * GB
    text = capacity_text(free_bytes=free, total_bytes=total)
    assert text == "4.0 GB used · 1.82 TB free of 1.82 TB"


def test_used_bytes_from_server_preferred():
    text = capacity_text(free_bytes=900 * GB, total_bytes=1 * TB, used_bytes=100 * GB)
    assert text.startswith("100.0 GB used · ")


def test_falls_back_to_server_text_without_bytes():
    assert capacity_text(free_human="1.8 TB", total_human="1.8 TB") == "1.8 TB free of 1.8 TB"
    assert capacity_text() == "—"


def test_format_size_units():
    assert format_size(512) == "512 B"
    assert format_size(3 * 1024 * 1024) == "3.0 MB"
    assert format_size(2 * TB) == "2.00 TB"
    assert format_size(None) is None
