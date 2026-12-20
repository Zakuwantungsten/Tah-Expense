"""One signal for "proof changed": every open proof view reloads.

Also the feedback of a manual action (link, unlink, mark…), shown by the
Proof page as a toast: ``busy`` while the server works, ``done`` when it
answered (the page keeps "updating" until its tables reload), ``failed``
when it did not (the error itself is shown by the action).
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal


class _ProofEvents(QObject):
    changed = Signal(object, object)  # range_from, range_to (ISO strings or None)
    busy = Signal(str)    # "Unlinking"
    done = Signal(str)    # "Unlinked"
    failed = Signal()

    def emit_changed(self, day_from: str | None, day_to: str | None) -> None:
        self.changed.emit(day_from, day_to)


proof_events = _ProofEvents()

__all__ = ["proof_events"]
