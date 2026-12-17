"""Proof pack PDF and Download all files (Phase 6): fetch, ask where, save."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Awaitable, Callable

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QMessageBox, QPushButton, QWidget

from tahmeed.services.api_client import ApiError


def _downloads() -> Path:
    d = Path.home() / "Downloads"
    return d if d.is_dir() else Path.home()


async def save_export(
    parent: QWidget,
    button: QPushButton | None,
    make: Callable[[], Awaitable[tuple[bytes, str]]],
    *,
    kind: str,
    open_after: bool = True,
) -> Path | None:
    """Run ``make()`` (bytes, suggested name) with the button busy, then save."""
    text = button.text() if button is not None else ""
    if button is not None:
        button.setEnabled(False)
        button.setText("Preparing…")
    try:
        data, name = await make()
    except ApiError as exc:
        QMessageBox.information(parent, kind, str(exc))
        return None
    except Exception as exc:  # noqa: BLE001 — network and the like
        QMessageBox.warning(parent, kind, f"Could not prepare the {kind.lower()}: {exc}")
        return None
    finally:
        if button is not None:
            button.setText(text)
            button.setEnabled(True)
    suffix = Path(name).suffix or ""
    filt = "PDF (*.pdf)" if suffix == ".pdf" else "Zip archive (*.zip)" if suffix == ".zip" else "All files (*)"
    target, _ = QFileDialog.getSaveFileName(parent, f"Save {kind.lower()}", str(_downloads() / name), filt)
    if not target:
        return None
    path = Path(target)
    try:
        path.write_bytes(data)
    except OSError as exc:
        QMessageBox.warning(parent, kind, f"Could not save: {exc}")
        return None
    if open_after:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path if suffix == ".pdf" else path.parent)))
    return path


def run_export(parent: QWidget, button: QPushButton | None, make: Callable[[], Awaitable[Any]],
               *, kind: str) -> None:
    from tahmeed.ui.async_utils import schedule_coro

    schedule_coro(save_export(parent, button, make, kind=kind))


__all__ = ["run_export", "save_export"]
