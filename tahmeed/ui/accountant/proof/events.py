"""One signal for "proof changed": every open proof view reloads."""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal


class _ProofEvents(QObject):
    changed = Signal(object, object)  # range_from, range_to (ISO strings or None)

    def emit_changed(self, day_from: str | None, day_to: str | None) -> None:
        self.changed.emit(day_from, day_to)


proof_events = _ProofEvents()

__all__ = ["proof_events"]
