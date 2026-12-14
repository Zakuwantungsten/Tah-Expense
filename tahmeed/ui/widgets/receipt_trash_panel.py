"""Paperwork → Trash — Windows Recycle Bin style for receipt files."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Optional

import qtawesome as qta
from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QLabel,
    QMenu,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from tahmeed.services.api_client import ApiError
from tahmeed.services.receipt_storage_service import (
    empty_receipt_trash,
    list_receipt_trash,
    list_receipt_trash_view,
    purge_receipt_trash,
    restore_all_receipt_trash,
    restore_receipt_trash,
    restore_receipt_trash_folder,
    trash_folder_file_ids,
)
from tahmeed.ui.dialogs.confirm_dialog import ask_confirm
from tahmeed.ui.widgets.feedback_bar import FeedbackBar
from tahmeed.ui.widgets.hover_checks import install_hover_checks
from tahmeed.ui.widgets.popup_styles import apply_light_menu, with_light_popups
from tahmeed.ui.widgets.receipt_file_viewer import open_receipt_viewer
from tahmeed.ui.widgets.upload_busy import UploadBusy
from tahmeed.ui.widgets.windows_command_bar import WindowsExplorerChrome

_BG = "#F3F4F6"
_CARD = "#FFFFFF"
_TEXT = "#111827"
_MUTED = "#6B7280"
_BORDER = "#E5E7EB"
_ACCENT = "#0077C5"
_SEL = "#E0F2FE"
_DANGER = "#B91C1C"

_PAGE_SS = with_light_popups(
    f"QWidget#ReceiptTrashPanel {{ background: {_BG}; color: {_TEXT}; }}"
)
_TABLE_SS = with_light_popups(f"""
QTableWidget {{
  border:1px solid {_BORDER}; border-radius:6px; background:{_CARD}; color:{_TEXT};
  font-size:12px; font-family:\"Segoe UI\"; gridline-color:#F3F4F6; alternate-background-color:#F8FAFC;
  selection-background-color:{_SEL}; selection-color:{_TEXT};
}}
QHeaderView::section {{
  background:{_BG}; border:none; border-bottom:1px solid {_BORDER};
  padding:6px 8px; font-weight:600; font-size:11px; font-family:\"Segoe UI\"; color:{_MUTED};
}}
""")


def _fmt_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.1f} MB"


def _fmt_when(value: Any) -> str:
    if isinstance(value, datetime):
        return value.strftime("%d/%m/%Y %H:%M")
    text = str(value or "").strip()
    if not text:
        return "—"
    return text.replace("T", " ")[:16]


_BATCH = 100


def _file_icon(name: str):
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext == "pdf":
        return qta.icon("mdi.file-pdf-box", color="#B91C1C")
    if ext in {"xls", "xlsx", "csv"}:
        return qta.icon("mdi.file-excel", color="#15803D")
    if ext in {"png", "jpg", "jpeg", "gif", "webp"}:
        return qta.icon("mdi.file-image", color=_ACCENT)
    return qta.icon("mdi.file-document-outline", color=_MUTED)


class ReceiptTrashPanel(QWidget):
    """Windows Recycle Bin analogue for soft-deleted receipt files.

    A deleted custom folder shows as ONE folder row (with its file count),
    like a deleted folder in the Windows Recycle Bin: double-click to look
    inside, Restore to bring the folder back whole with every file.
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("ReceiptTrashPanel")
        self.setStyleSheet(_PAGE_SS)
        self._rows: list[dict[str, Any]] = []  # {"_kind": "folder"|"file", ...}
        self._folder: dict[str, Any] | None = None  # drilled-in deleted folder
        self._grouped = True  # False on an API without /trash/view
        self._build()
        asyncio.ensure_future(self.refresh())

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        self._chrome = WindowsExplorerChrome(
            search_placeholder="Search Trash",
            address="Paperwork > Trash",
        )
        self._chrome.set_address_icon("mdi.trash-can-outline")
        self._chrome.set_nav_enabled(back=False, forward=False, up=False)
        self._chrome.refresh_clicked.connect(
            lambda: asyncio.ensure_future(self.refresh())
        )
        self._chrome.up_clicked.connect(self._go_up)
        self._chrome.search_submitted.connect(
            lambda _q: asyncio.ensure_future(self.refresh())
        )
        self._search = self._chrome.search

        ribbon = self._chrome.ribbon
        ribbon.add_button(
            "restore",
            "mdi.restore",
            "Restore selected (folders come back whole)",
            lambda: asyncio.ensure_future(self._restore_selected()),
        )
        ribbon.add_button(
            "restore_all",
            "mdi.folder-clock-outline",
            "Restore all items",
            lambda: asyncio.ensure_future(self._restore_all()),
        )
        ribbon.add_sep()
        ribbon.add_button(
            "delete",
            "mdi.delete-forever",
            "Delete permanently",
            lambda: asyncio.ensure_future(self._purge_selected()),
            color=_DANGER,
        )
        ribbon.add_button(
            "empty",
            "mdi.delete-empty-outline",
            "Empty Trash",
            lambda: asyncio.ensure_future(self._empty_trash()),
            color=_DANGER,
        )
        ribbon.add_sep()
        ribbon.add_button(
            "check_all",
            "mdi.checkbox-marked-outline",
            "Select all",
            lambda: self._set_checks(True),
        )
        ribbon.add_button(
            "clear_checks",
            "mdi.checkbox-blank-outline",
            "Clear selection",
            lambda: self._set_checks(False),
        )
        ribbon.add_button(
            "view",
            "mdi.eye-outline",
            "View",
            self._view_selected,
        )
        ribbon.add_stretch()
        self._cmd = ribbon
        root.addWidget(self._chrome)

        self._table = QTableWidget(0, 5)
        self._table.setHorizontalHeaderLabels(
            ["Name", "Original location", "Date deleted", "Size", "Item type"]
        )
        self._table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        self._table.verticalHeader().setVisible(False)
        self._table.setShowGrid(False)
        self._table.setContextMenuPolicy(Qt.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._context_menu)
        self._table.cellDoubleClicked.connect(self._on_double_click)
        self._table.setStyleSheet(_TABLE_SS)
        hdr = self._table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self._hover_checks = install_hover_checks(self._table)
        self._feedback = FeedbackBar(self)
        root.addWidget(self._feedback)
        root.addWidget(self._table, 1)

        self._status = QLabel("")
        self._status.setStyleSheet(
            f"color:{_MUTED}; font-size:11px; font-family:\"Segoe UI\"; background:transparent;"
        )
        root.addWidget(self._status)

    # ── load ──────────────────────────────────────────────────────────────

    async def refresh(self) -> None:
        q = self._search.text().strip()
        folder_id = str((self._folder or {}).get("folder_id") or "")
        try:
            if self._grouped:
                try:
                    payload = await list_receipt_trash_view(q=q, folder_id=folder_id)
                except ApiError as exc:
                    if exc.status_code not in (404, 405):
                        raise
                    self._grouped = False  # older API: flat list
                    self._folder = None
            if not self._grouped:
                payload = await list_receipt_trash(q=q, limit=500)
        except Exception as exc:
            QMessageBox.critical(self, "Trash", str(exc))
            return
        folders = list(payload.get("folders") or []) if not folder_id else []
        files = list(payload.get("items") or [])
        self._rows = [{"_kind": "folder", **f} for f in folders] + [
            {"_kind": "file", **f} for f in files
        ]
        total = int(payload.get("total") or len(files))
        self._fill()
        if folder_id:
            label = str(self._folder.get("display_label") or self._folder.get("label") or "")
            self._chrome.set_address(f"Paperwork > Trash > {label}", push_history=False)
            self._status.setText(
                f"{len(files)} file(s) inside deleted folder “{label}” · "
                "Restore brings back the files and the folder"
            )
        else:
            self._chrome.set_address("Paperwork > Trash", push_history=False)
            bits = []
            if folders:
                bits.append(f"{len(folders)} folder(s)")
            bits.append(f"{len(files)} file(s) shown")
            text = " · ".join(bits) + f" · {total} file(s) in Trash"
            if q:
                text = f"Matching “{q}” · " + text
            self._status.setText(text)
        self._chrome.set_nav_enabled(back=False, forward=False, up=bool(folder_id))
        self._sync_cmd()

    def _fill(self) -> None:
        self._table.setRowCount(0)
        for row in self._rows:
            r = self._table.rowCount()
            self._table.insertRow(r)
            if row["_kind"] == "folder":
                n = int(row.get("file_count") or 0)
                subs = int(row.get("subfolders") or 0)
                kind = f"File folder · {n} file(s)" + (
                    f" · {subs} subfolder(s)" if subs else ""
                )
                values = [
                    QTableWidgetItem(
                        qta.icon("mdi.folder", color="#D97706"),
                        str(row.get("display_label") or row.get("label") or "Folder"),
                    ),
                    QTableWidgetItem(str(row.get("original_location") or "—")),
                    QTableWidgetItem(_fmt_when(row.get("trashed_at"))),
                    QTableWidgetItem(_fmt_size(int(row.get("total_size") or 0))),
                    QTableWidgetItem(kind),
                ]
                values[0].setToolTip(
                    "Deleted folder — double-click to see its files, "
                    "Restore to bring it back whole"
                )
            else:
                name = str(row.get("original_filename") or "—")
                where = str(row.get("folder_path") or "")
                loc = str(row.get("original_location") or "—")
                values = [
                    QTableWidgetItem(_file_icon(name), name),
                    QTableWidgetItem(f"{where} · {loc}" if where else loc),
                    QTableWidgetItem(_fmt_when(row.get("trashed_at"))),
                    QTableWidgetItem(_fmt_size(int(row.get("size") or 0))),
                    QTableWidgetItem(str(row.get("item_type") or "File")),
                ]
            for c, cell in enumerate(values):
                cell.setData(Qt.UserRole, row)
                cell.setForeground(QBrush(QColor(_TEXT)))
                self._table.setItem(r, c, cell)

    def _sync_cmd(self) -> None:
        has = bool(self._rows)
        self._cmd.set_enabled("restore_all", has and self._folder is None)
        self._cmd.set_enabled("empty", has and self._folder is None)

    # ── navigation ────────────────────────────────────────────────────────

    def _on_double_click(self, row: int, _col: int) -> None:
        cell = self._table.item(row, 0)
        data = cell.data(Qt.UserRole) if cell else None
        if isinstance(data, dict) and data.get("_kind") == "folder":
            self._folder = dict(data)
            self._search.clear()
            asyncio.ensure_future(self.refresh())
            return
        self._view_selected()

    def _go_up(self) -> None:
        if self._folder is not None:
            self._folder = None
            asyncio.ensure_future(self.refresh())

    # ── selection ─────────────────────────────────────────────────────────

    def _set_checks(self, checked: bool) -> None:
        if checked:
            self._table.selectAll()
        else:
            self._table.clearSelection()

    def _selected_rows(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in self._table.selectedItems():
            if item.column() != 0:
                continue
            row = item.data(Qt.UserRole) or {}
            key = f"{row.get('_kind')}:{row.get('id') or row.get('folder_id')}"
            if key not in seen:
                seen.add(key)
                out.append(row)
        return out

    def _checked_or_selected_ids(self) -> list[str]:
        """File ids of the selected file rows (folder rows excluded)."""
        return [
            str(r.get("id"))
            for r in self._selected_rows()
            if r.get("_kind") == "file" and r.get("id")
        ]

    def _view_selected(self) -> None:
        ids = self._checked_or_selected_ids()
        if not ids:
            QMessageBox.information(self, "Trash", "Select a file first.")
            return
        fid = ids[0]
        name = next(
            (
                str(r.get("original_filename") or "")
                for r in self._rows
                if str(r.get("id") or "") == fid
            ),
            "",
        )
        open_receipt_viewer(self, fid, title_hint=name)

    def _context_menu(self, pos) -> None:
        index = self._table.indexAt(pos)
        if index.isValid() and not self._table.selectionModel().isRowSelected(
            index.row(), index.parent()
        ):
            self._table.selectRow(index.row())
        rows = self._selected_rows()
        menu = apply_light_menu(QMenu(self))
        open_act = menu.addAction("Open")
        restore_act = menu.addAction(
            "Restore folder with all its files"
            if rows and all(r.get("_kind") == "folder" for r in rows)
            else "Restore"
        )
        purge_act = menu.addAction("Delete permanently")
        chosen = menu.exec(self._table.viewport().mapToGlobal(pos))
        if chosen == open_act and index.isValid():
            self._on_double_click(index.row(), 0)
        elif chosen == restore_act:
            asyncio.ensure_future(self._restore_selected())
        elif chosen == purge_act:
            asyncio.ensure_future(self._purge_selected())

    # ── actions ───────────────────────────────────────────────────────────

    async def _run_restore(
        self,
        folders: list[dict[str, Any]],
        files: list[dict[str, Any]],
        *,
        title: str,
    ) -> tuple[int, int]:
        """Restore folders (whole) + loose files in the transfer window."""
        from tahmeed.services.chunked_transfer import TransferProgress

        total_files = len(files) + sum(int(f.get("file_count") or 0) for f in folders)
        total_bytes = sum(int(f.get("size") or 0) for f in files) + sum(
            int(f.get("total_size") or 0) for f in folders
        )
        restored = 0
        folders_back = 0
        with UploadBusy(self, "Restoring…", title=title) as busy:
            progress = TransferProgress(
                bytes_total=total_bytes,
                files_total=max(1, total_files),
                on_progress=busy.transfer_callback(verb="Restoring", destination="Records"),
            )
            progress.emit(force=True)
            for f in folders:
                label = str(f.get("display_label") or f.get("label") or "")
                progress.set_phase("uploading", current=f"Folder {label}")
                res = await restore_receipt_trash_folder(str(f.get("folder_id")))
                restored += int(res.get("restored") or 0)
                folders_back += 1
                progress.add_bytes(int(f.get("total_size") or 0), current=label)
                for _ in range(int(f.get("file_count") or 0)):
                    progress.file_finished(label)
            for start in range(0, len(files), _BATCH):
                batch = files[start : start + _BATCH]
                res = await restore_receipt_trash([str(r.get("id")) for r in batch])
                restored += int(res.get("restored") or 0)
                progress.add_bytes(
                    sum(int(r.get("size") or 0) for r in batch),
                    current=str(batch[-1].get("original_filename") or ""),
                )
                for r in batch:
                    progress.file_finished(str(r.get("original_filename") or ""))
            progress.set_phase("done")
        return restored, folders_back

    def _restored_message(self, restored: int, folders: int) -> str:
        text = f"Restored {restored} file(s)"
        if folders:
            text += f" and {folders} folder(s)"
        return text + " — they are back in Paperwork → Records."

    async def _restore_selected(self) -> None:
        rows = self._selected_rows()
        folders = [r for r in rows if r.get("_kind") == "folder"]
        files = [r for r in rows if r.get("_kind") == "file" and r.get("id")]
        if not folders and not files:
            QMessageBox.information(self, "Trash", "Select item(s) to restore.")
            return
        n_files = len(files) + sum(int(f.get("file_count") or 0) for f in folders)
        lines = [f"• Folder “{f.get('display_label') or f.get('label')}” — "
                 f"{int(f.get('file_count') or 0)} file(s), restored whole"
                 for f in folders]
        if files:
            lines.append(f"• {len(files)} file(s) — back into their original folder")
        if not ask_confirm(
            self,
            title="Restore",
            heading=f"Restore {n_files} file(s)?",
            body="\n".join(lines),
            accept_label="Restore",
            destructive=False,
        ):
            return
        try:
            restored, back = await self._run_restore(folders, files, title="Restore")
        except Exception as exc:
            QMessageBox.critical(self, "Restore failed", str(exc))
            await self.refresh()
            return
        if self._folder is not None and any(
            str(f.get("folder_id")) == str(self._folder.get("folder_id")) for f in folders
        ):
            self._folder = None
        await self.refresh()
        self._feedback.show_message(self._restored_message(restored, back))

    async def _restore_all(self) -> None:
        if not self._rows and self._folder is None:
            return
        if not ask_confirm(
            self,
            title="Restore all items",
            heading="Restore everything in Trash?",
            body="All files return to Records / Receipt storage, and deleted "
            "folders come back with them.",
            accept_label="Restore all",
            destructive=False,
        ):
            return
        restored = back = 0
        try:
            if self._grouped:
                view = await list_receipt_trash_view()
                folders = list(view.get("folders") or [])
                files = list(view.get("items") or [])
                restored, back = await self._run_restore(
                    folders, files, title="Restore all items"
                )
            # Sweep anything past the listed page (also the older-API path).
            with UploadBusy(self, "Finishing restore…", title="Restore all items"):
                result = await restore_all_receipt_trash()
            restored += int(result.get("restored") or 0)
            back += int(result.get("revived_folders") or 0)
        except Exception as exc:
            QMessageBox.critical(self, "Restore all failed", str(exc))
        self._folder = None
        await self.refresh()
        self._feedback.show_message(self._restored_message(restored, back))

    async def _purge_selected(self) -> None:
        rows = self._selected_rows()
        folders = [r for r in rows if r.get("_kind") == "folder"]
        ids = self._checked_or_selected_ids()
        if not folders and not ids:
            QMessageBox.information(
                self, "Trash", "Select item(s) to delete permanently."
            )
            return
        n_files = len(ids) + sum(int(f.get("file_count") or 0) for f in folders)
        if not ask_confirm(
            self,
            title="Delete permanently",
            heading=f"Permanently delete {n_files} file(s)?",
            body=(
                "This cannot be undone. Files linked to expenses are unlinked "
                "from those expenses, then removed."
            ),
            accept_label="Delete permanently",
            destructive=True,
        ):
            return
        purged = skipped = 0
        failed = ""
        try:
            with UploadBusy(self, "Deleting permanently…", title="Delete permanently") as busy:
                for f in folders:
                    ids.extend(await trash_folder_file_ids(str(f.get("folder_id"))))
                for start in range(0, len(ids), _BATCH):
                    busy.update(
                        f"Deleting permanently… {min(start + _BATCH, len(ids))} "
                        f"of {len(ids)} file(s)",
                        value=start,
                        maximum=max(1, len(ids)),
                    )
                    result = await purge_receipt_trash(ids[start : start + _BATCH])
                    purged += int(result.get("purged") or 0)
                    skipped += int(result.get("skipped") or 0)
        except Exception as exc:
            failed = str(exc)
        if any(str(f.get("folder_id")) == str((self._folder or {}).get("folder_id")) for f in folders):
            self._folder = None
        await self.refresh()
        text = f"Permanently deleted {purged} file(s)" + (
            f" · {skipped} skipped" if skipped else ""
        )
        if failed:
            self._feedback.show_message(f"{text} — then stopped: {failed}", tone="warn")
        else:
            self._feedback.show_message(text + ".")

    async def _empty_trash(self) -> None:
        if not self._rows:
            return
        if not ask_confirm(
            self,
            title="Empty Trash",
            heading="Empty Trash?",
            body=(
                "Permanently deletes all items in Trash. "
                "Expense-linked files are unlinked first. This cannot be undone."
            ),
            accept_label="Empty Trash",
            destructive=True,
        ):
            return
        try:
            with UploadBusy(self, "Emptying Trash…", title="Empty Trash") as busy:
                busy.update("Permanently deleting everything in Trash…", value=0, maximum=0)
                result = await empty_receipt_trash()
        except Exception as exc:
            QMessageBox.critical(self, "Empty Trash failed", str(exc))
            return
        purged = int(result.get("purged") or 0)
        skipped = int(result.get("skipped") or 0)
        self._folder = None
        await self.refresh()
        self._feedback.show_message(
            f"Trash emptied — {purged} file(s) permanently deleted"
            + (f" · {skipped} skipped" if skipped else "")
            + "."
        )
