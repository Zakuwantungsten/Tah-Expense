"""Records "Group by" — how an upload is foldered inside its destination.

Shared by the Save to… dialog and the Records panel so both pickers behave
the same. The server stores the mode on each file (``record.grouping``) and
remembers the last mode used per folder (``destinations.groupings``).

* ``day``   → …/<folder>/YYYY/MM/DD/
* ``month`` → …/<folder>/YYYY/MM/   (default)
* ``year``  → …/<folder>/YYYY/
* ``flat``  → …/<folder>/            (no date sub-folders)

Changing the mode only affects new uploads — files already filed stay put.
"""

from __future__ import annotations

from typing import Any, Mapping

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QComboBox, QDateEdit

DEFAULT_GROUPING = "month"

GROUPING_OPTIONS: tuple[tuple[str, str], ...] = (
    ("day", "By date"),
    ("month", "By month"),
    ("year", "By year"),
    ("flat", "No grouping"),
)

_GROUPING_TIPS: dict[str, str] = {
    "day": "One folder per day: …/YYYY/MM/DD/",
    "month": "One folder per month: …/YYYY/MM/ (default)",
    "year": "One folder per year — the whole year's records together: …/YYYY/",
    "flat": "Everything straight into the folder — no date sub-folders",
}

# Display format of the "File as" picker for each mode.
_DATE_FORMATS: dict[str, str] = {
    "day": "yyyy-MM-dd",
    "month": "MMM yyyy",
    "year": "yyyy",
    "flat": "yyyy-MM-dd",
}


def normalize_grouping(value: Any) -> str:
    key = str(value or "").strip().lower()
    return key if key in dict(GROUPING_OPTIONS) else DEFAULT_GROUPING


def grouping_label(value: Any) -> str:
    return dict(GROUPING_OPTIONS)[normalize_grouping(value)]


def grouping_key(kind: str, row: Mapping[str, Any] | None) -> str:
    """Same key the server uses: ``custom:<id>`` or ``<kind>:<ref_key>``."""
    kind = (kind or "").strip().lower()
    row = row or {}
    if kind == "custom":
        return f"custom:{str(row.get('id') or row.get('folder_id') or '').strip()}"
    return f"{kind}:{' '.join(str(row.get('ref_key') or '').split())}"


def remembered_grouping(
    groupings: Mapping[str, str] | None, kind: str, row: Mapping[str, Any] | None
) -> str:
    """The folder's previous mode, else the default (month)."""
    if not row:
        return DEFAULT_GROUPING
    return normalize_grouping((groupings or {}).get(grouping_key(kind, row)))


def make_grouping_combo(style_sheet: str = "") -> QComboBox:
    combo = QComboBox()
    for key, label in GROUPING_OPTIONS:
        combo.addItem(label, key)
        combo.setItemData(combo.count() - 1, _GROUPING_TIPS[key], Qt.ToolTipRole)
    combo.setCurrentIndex(combo.findData(DEFAULT_GROUPING))
    combo.setToolTip(
        "How these files are grouped inside the folder.\n"
        "Picking a folder selects the mode it was last used with.\n"
        "Changing it only affects this upload — filed files never move."
    )
    if style_sheet:
        combo.setStyleSheet(style_sheet)
    return combo


def combo_grouping(combo: QComboBox) -> str:
    return normalize_grouping(combo.currentData())


def set_combo_grouping(combo: QComboBox, value: Any) -> None:
    idx = combo.findData(normalize_grouping(value))
    if idx >= 0 and idx != combo.currentIndex():
        combo.setCurrentIndex(idx)


def apply_grouping_to_date_edit(edit: QDateEdit, value: Any) -> None:
    """Adapt the "File as" picker: full date / month / year / not used."""
    mode = normalize_grouping(value)
    edit.setDisplayFormat(_DATE_FORMATS[mode])
    edit.setEnabled(mode != "flat")
    if mode == "flat":
        edit.setToolTip(
            "No grouping — files go straight into the folder.\n"
            "Today's date is still kept on each file for search."
        )
    else:
        edit.setToolTip(f"File as — {_GROUPING_TIPS[mode]}")


def grouping_path_hint(value: Any, day: QDate) -> str:
    """Where files land under the folder: ``2026/12/17``, ``2026/12``, ``2026``, ``""``."""
    mode = normalize_grouping(value)
    if mode == "flat":
        return ""
    if mode == "year":
        return day.toString("yyyy")
    if mode == "month":
        return day.toString("yyyy/MM")
    return day.toString("yyyy/MM/dd")


def upload_file_date(value: Any, day: QDate) -> str:
    """ISO date sent with the upload (flat → today, kept as information)."""
    if normalize_grouping(value) == "flat":
        return QDate.currentDate().toString("yyyy-MM-dd")
    return day.toString("yyyy-MM-dd")
