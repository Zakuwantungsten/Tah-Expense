"""Toolbar multi-select filter: a combo-looking button that opens the Excel
▾ checklist popup (search · Select All · tick many · Apply).

Empty selection = "All" (no filter), same contract as the column ▾ filters.
"""

from __future__ import annotations

from typing import Iterable, List, Optional, Set

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtWidgets import QPushButton

from tahmeed.ui.widgets.excel_column_filter import ExcelColumnFilterPopup


class MultiSelectFilterButton(QPushButton):
    """Searchable multi-select for a toolbar (e.g. All Trucks / All Categories)."""

    selection_changed = Signal()

    def __init__(
        self,
        all_label: str,
        noun_plural: str,
        *,
        title: str = "",
        sort_kind: str = "text",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._all_label = all_label
        self._noun_plural = noun_plural
        self._title = title or all_label
        self._sort_kind = sort_kind
        self._values: Set[str] = set()
        self._selected: Set[str] = set()
        self._popup: Optional[ExcelColumnFilterPopup] = None
        self.setCursor(Qt.PointingHandCursor)
        self.clicked.connect(self._open_popup)
        self._refresh_text()

    # ── Public API ────────────────────────────────────────────────────────
    def set_values(self, values: Iterable[str]) -> None:
        """Replace the option list; keeps the current selection (no signal)."""
        self._values = {str(v) for v in (values or []) if str(v).strip()}

    def values(self) -> Set[str]:
        return set(self._values)

    def selected(self) -> List[str]:
        """Sorted selection; empty list = All (no filter)."""
        return sorted(self._selected, key=lambda v: (v.lower(), v))

    def set_selected(self, values: Iterable[str], *, emit: bool = False) -> None:
        new = {str(v) for v in (values or []) if str(v).strip()}
        if new == self._selected:
            return
        self._selected = new
        self._refresh_text()
        if emit:
            self.selection_changed.emit()

    def clear_selection(self, *, emit: bool = False) -> None:
        self.set_selected((), emit=emit)

    # ── Internals ─────────────────────────────────────────────────────────
    def _refresh_text(self) -> None:
        sel = self.selected()
        if not sel:
            text = self._all_label
            tip = f"{self._all_label} — click to search and pick one or more"
        elif len(sel) == 1:
            text = sel[0]
            tip = sel[0]
        else:
            text = f"{len(sel)} {self._noun_plural}"
            tip = "\n".join(sel[:40]) + ("\n…" if len(sel) > 40 else "")
        self.setText(f"{text}  ▾")
        self.setToolTip(tip)
        self.setProperty("active", bool(sel))
        self.style().unpolish(self)
        self.style().polish(self)

    def _open_popup(self) -> None:
        if self._popup is not None:
            try:
                self._popup.close()
            except RuntimeError:
                pass
            self._popup = None
        popup = ExcelColumnFilterPopup(
            self._values | self._selected,
            set(self._selected),
            parent=self,
            column_label=self._title,
            sort_kind=self._sort_kind,
            show_sort=False,
            clear_label="Clear (show all)",
        )
        popup.applied.connect(self._on_applied)
        popup.adjustSize()
        popup.move(self.mapToGlobal(QPoint(0, self.height() + 2)))
        popup.show()
        self._popup = popup

    def _on_applied(self, accepted) -> None:
        self.set_selected(set(accepted or ()), emit=True)
