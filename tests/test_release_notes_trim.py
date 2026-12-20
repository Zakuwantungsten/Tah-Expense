"""Signed manifest notes stay under the updater's limit (newest entries kept)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _script():
    spec = importlib.util.spec_from_file_location(
        "create_signed_release", ROOT / "scripts" / "create_signed_release.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def test_keeps_whole_newest_entries_within_limit() -> None:
    mod = _script()
    text = "- 3.0.0: new\n- 2.0.0: " + "x" * 30 + "\n- 1.0.0: old\n"
    out = mod.manifest_notes(text, limit=60)  # 13 + 40 fit; the third (13) would not
    assert out == "- 3.0.0: new\n- 2.0.0: " + "x" * 30 + "\n"


def test_real_notes_fit_and_start_with_current_version() -> None:
    mod = _script()
    from tahmeed.version import APP_VERSION

    notes = mod.manifest_notes((ROOT / "releases" / "notes.md").read_text("utf-8"))
    assert len(notes) <= 20_000
    assert notes.startswith(f"- {APP_VERSION}:")
    assert notes.endswith("\n")


def test_single_huge_entry_is_refused() -> None:
    with pytest.raises(SystemExit):
        _script().manifest_notes("- 9.9.9: " + "x" * 50 + "\n", limit=20)
