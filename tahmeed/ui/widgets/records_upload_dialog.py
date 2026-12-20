"""Records upload window — files and whole folders in one go.

Shows every picked folder as a tick-box tree (Explorer order) next to any
loose files. Untick a branch to leave it out. Folders keep their structure
inside the Records target; matching folder names are reused.
"""

from __future__ import annotations

from pathlib import Path
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QTreeWidgetItemIterator,
    QVBoxLayout,
    QWidget,
)

import qtawesome as qta

from tahmeed.services.chunked_transfer import format_bytes
from tahmeed.services.records_folder_upload import (
    ScanResult,
    UploadPlan,
    plan_batches,
    scan_tree,
    skip_file,
)
from tahmeed.ui.file_dialogs import preferred_open_directory, remember_open_path
from tahmeed.ui.widgets.records_grouping import (
    combo_grouping,
    make_grouping_combo,
    set_combo_grouping,
)

_TEXT = "#111827"
_MUTED = "#6B7280"
_BORDER = "#E5E7EB"
_ACCENT = "#0077C5"
_FOLDER = "#D97706"

_SS = f"""
QDialog {{ background:#FFFFFF; }}
QLabel {{ color:{_TEXT}; font-family:"Segoe UI"; font-size:12px; }}
QTreeWidget {{
  border:1px solid {_BORDER}; border-radius:6px; font-family:"Segoe UI"; font-size:12px;
  color:{_TEXT}; background:#FFFFFF; alternate-background-color:#F8FAFC;
}}
QHeaderView::section {{
  background:#F8FAFC; color:{_MUTED}; font-family:"Segoe UI"; font-size:11px; font-weight:600;
  border:none; border-bottom:1px solid {_BORDER}; padding:5px 8px;
}}
QPushButton {{
  font-family:"Segoe UI"; font-size:12px; padding:5px 12px; border-radius:4px;
  border:1px solid {_BORDER}; background:#FFFFFF; color:{_TEXT};
}}
QPushButton:hover {{ background:#F3F4F6; }}
QCheckBox {{ font-family:"Segoe UI"; font-size:12px; color:{_TEXT}; }}
"""

# Item roles
_ROLE = Qt.UserRole
_KIND_DIR, _KIND_OWN, _KIND_LOOSE = "dir", "own", "loose"


def _plural(n: int, word: str) -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


class RecordsUploadDialog(QDialog):
    """Pick what to upload; :meth:`plan` returns the batches once accepted."""

    def __init__(
        self,
        parent: QWidget | None,
        *,
        target_label: str,
        target_is_top: bool,
        scans: list[ScanResult],
        loose_files: list[str],
        grouping: str = "flat",
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Upload to Records")
        self.setStyleSheet(_SS)
        self.resize(760, 560)
        self._target_is_top = target_is_top
        self._scans: list[ScanResult | None] = []
        self._loose: list[str] = []
        self._items: dict[tuple[int, tuple[str, ...]], QTreeWidgetItem] = {}
        self._own: dict[tuple[int, tuple[str, ...]], QTreeWidgetItem] = {}

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 12)
        lay.setSpacing(10)

        head = QLabel(f"Upload into  <b>{target_label}</b>")
        head.setTextFormat(Qt.RichText)
        lay.addWidget(head)
        sub = QLabel(
            "Folders keep their subfolders and files exactly as they are on disk. "
            "A folder that already exists in Records with the same name is reused. "
            "Untick anything you want to leave out."
        )
        sub.setWordWrap(True)
        sub.setStyleSheet(f"color:{_MUTED}; font-size:11px;")
        lay.addWidget(sub)

        tools = QHBoxLayout()
        add_dir = QPushButton(qta.icon("mdi.folder-plus-outline", color=_FOLDER), " Add folder…")
        add_dir.clicked.connect(self._add_folder)
        add_files = QPushButton(qta.icon("mdi.file-plus-outline", color=_ACCENT), " Add files…")
        add_files.clicked.connect(self._add_files)
        remove = QPushButton(qta.icon("mdi.close", color="#B91C1C"), " Remove")
        remove.setToolTip("Take the highlighted top-level folder or file off this list")
        remove.clicked.connect(self._remove_selected)
        tools.addWidget(add_dir)
        tools.addWidget(add_files)
        tools.addWidget(remove)
        tools.addStretch(1)
        lay.addLayout(tools)

        self._tree = QTreeWidget()
        self._tree.setColumnCount(3)
        self._tree.setHeaderLabels(["Name", "Files", "Size"])
        self._tree.setAlternatingRowColors(True)
        self._tree.setUniformRowHeights(True)
        hdr = self._tree.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        self._tree.setColumnWidth(1, 90)
        self._tree.setColumnWidth(2, 90)
        self._tree.itemChanged.connect(lambda *_: self._summary_timer.start())
        lay.addWidget(self._tree, 1)

        opts = QHBoxLayout()
        self._keep_top = QCheckBox("Create a folder for each picked folder (e.g. “sorted_docs”)")
        self._keep_top.setChecked(True)
        self._keep_top.setToolTip(
            "On: the picked folder itself is made inside the target.\n"
            "Off: only what is inside it goes into the target."
        )
        if target_is_top:
            self._keep_top.setEnabled(False)
            self._keep_top.setToolTip(
                "At the top of Custom folders, each picked folder becomes a "
                "top-level folder."
            )
        self._keep_top.toggled.connect(lambda *_: self._summary_timer.start())
        opts.addWidget(self._keep_top)
        opts.addStretch(1)
        opts.addWidget(QLabel("Group by"))
        self._grouping = make_grouping_combo()
        set_combo_grouping(self._grouping, grouping)
        self._grouping.setToolTip(
            "No grouping keeps your structure as it is.\n"
            "By month / year / date adds YYYY/MM folders inside every folder, "
            "using the toolbar's File as date."
        )
        opts.addWidget(self._grouping)
        lay.addLayout(opts)

        self._summary = QLabel("")
        self._summary.setStyleSheet(f"color:{_MUTED}; font-size:11px;")
        lay.addWidget(self._summary)

        self._buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self._ok = self._buttons.button(QDialogButtonBox.Ok)
        self._ok.setText("Upload")
        self._ok.setStyleSheet(
            f"QPushButton{{background:{_ACCENT};color:#FFFFFF;border:none;}}"
            "QPushButton:disabled{background:#93C5FD;}"
        )
        self._buttons.accepted.connect(self._accept)
        self._buttons.rejected.connect(self.reject)
        lay.addWidget(self._buttons)

        self._summary_timer = QTimer(self)
        self._summary_timer.setSingleShot(True)
        self._summary_timer.setInterval(60)
        self._summary_timer.timeout.connect(self._update_summary)

        self._tree.blockSignals(True)
        for scan in scans:
            self._add_scan(scan)
        self._add_loose(loose_files)
        self._tree.blockSignals(False)
        self._update_summary()

    # ── building the tree ─────────────────────────────────────────────────
    def _add_scan(self, scan: ScanResult) -> None:
        if any(s.root == scan.root for s in self._scans if s is not None):
            return
        idx = len(self._scans)
        self._scans.append(scan)
        totals: dict[tuple[str, ...], tuple[int, int]] = {}
        for d in reversed(scan.dirs):
            n, s = len(d.files), d.size
            for other, (cn, cs) in totals.items():
                if len(other) == len(d.rel) + 1 and other[: len(d.rel)] == d.rel:
                    n += cn
                    s += cs
            totals[d.rel] = (n, s)
        flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable
        for d in scan.dirs:
            parent_item = self._items.get((idx, d.rel[:-1])) if d.rel else None
            name = d.rel[-1] if d.rel else scan.name
            n, s = totals[d.rel]
            item = QTreeWidgetItem([name, f"{n:,}", format_bytes(s)])
            item.setIcon(0, qta.icon("mdi.folder", color=_FOLDER))
            item.setData(0, _ROLE, (_KIND_DIR, idx, d.rel))
            item.setFlags(flags | (Qt.ItemIsAutoTristate if d.has_subdirs else Qt.NoItemFlags))
            item.setCheckState(0, Qt.Checked)
            if not d.rel:
                item.setToolTip(0, str(scan.root))
            for col in (1, 2):
                item.setTextAlignment(col, Qt.AlignRight | Qt.AlignVCenter)
            if parent_item is None:
                self._tree.addTopLevelItem(item)
            else:
                parent_item.addChild(item)
            self._items[(idx, d.rel)] = item
            if d.has_subdirs and d.files:
                own = QTreeWidgetItem(
                    [f"Files in “{name}”", f"{len(d.files):,}", format_bytes(d.size)]
                )
                own.setIcon(0, qta.icon("mdi.file-multiple-outline", color=_MUTED))
                own.setData(0, _ROLE, (_KIND_OWN, idx, d.rel))
                own.setFlags(flags)
                own.setCheckState(0, Qt.Checked)
                for col in (1, 2):
                    own.setTextAlignment(col, Qt.AlignRight | Qt.AlignVCenter)
                item.insertChild(0, own)
                self._own[(idx, d.rel)] = own
        top = self._items.get((idx, ()))
        if top is not None:
            top.setExpanded(True)

    def _add_loose(self, files: list[str]) -> None:
        flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable
        for path in files:
            if path in self._loose:
                continue
            p = Path(path)
            if not p.is_file() or skip_file(p.name):
                continue
            self._loose.append(path)
            try:
                size = p.stat().st_size
            except OSError:
                size = 0
            item = QTreeWidgetItem([p.name, "1", format_bytes(size)])
            item.setIcon(0, qta.icon("mdi.file-outline", color=_ACCENT))
            item.setToolTip(0, path)
            item.setData(0, _ROLE, (_KIND_LOOSE, path, ()))
            item.setFlags(flags)
            item.setCheckState(0, Qt.Checked)
            for col in (1, 2):
                item.setTextAlignment(col, Qt.AlignRight | Qt.AlignVCenter)
            self._tree.addTopLevelItem(item)

    def _add_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, "Add a folder to upload", preferred_open_directory()
        )
        if not path:
            return
        remember_open_path(path)
        QGuiApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            scan = scan_tree(path)
        except Exception as exc:
            QGuiApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Add folder", f"Could not read the folder:\n{exc}")
            return
        QGuiApplication.restoreOverrideCursor()
        self._tree.blockSignals(True)
        self._add_scan(scan)
        self._tree.blockSignals(False)
        self._update_summary()

    def _add_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Add files to upload", preferred_open_directory(), "All files (*.*)"
        )
        if not paths:
            return
        remember_open_path(paths[0])
        self._tree.blockSignals(True)
        self._add_loose(list(paths))
        self._tree.blockSignals(False)
        self._update_summary()

    def _remove_selected(self) -> None:
        for item in list(self._tree.selectedItems()):
            if item.parent() is not None:
                continue
            kind, key, _rel = item.data(0, _ROLE)
            if kind == _KIND_DIR:
                self._scans[key] = None
                for k in [k for k in self._items if k[0] == key]:
                    self._items.pop(k)
                for k in [k for k in self._own if k[0] == key]:
                    self._own.pop(k)
            elif kind == _KIND_LOOSE and key in self._loose:
                self._loose.remove(key)
            self._tree.takeTopLevelItem(self._tree.indexOfTopLevelItem(item))
        self._update_summary()

    # ── result ────────────────────────────────────────────────────────────
    @property
    def grouping(self) -> str:
        return combo_grouping(self._grouping)

    def _keep_top_folder(self) -> bool:
        return self._target_is_top or self._keep_top.isChecked()

    def plan(self) -> UploadPlan:
        keep_top = self._keep_top_folder()
        picks: list[tuple[tuple[str, ...], list[str], bool]] = []
        loose: list[str] = []
        for idx, scan in enumerate(self._scans):
            if scan is None:
                continue
            for d in scan.dirs:
                item = self._items.get((idx, d.rel))
                if item is None:
                    continue
                state = item.checkState(0)
                own = self._own.get((idx, d.rel))
                if own is not None:
                    take_files = own.checkState(0) == Qt.Checked
                else:
                    take_files = (not d.has_subdirs) and state == Qt.Checked
                files = list(d.files) if take_files else []
                rel = ((scan.name,) if keep_top else ()) + d.rel
                if not rel:
                    loose.extend(files)  # picked folder's own files → target
                    continue
                picks.append((rel, files, state != Qt.Unchecked))
        it = QTreeWidgetItemIterator(self._tree)
        while it.value():
            item = it.value()
            data = item.data(0, _ROLE) or ()
            if data and data[0] == _KIND_LOOSE and item.checkState(0) == Qt.Checked:
                loose.append(str(data[1]))
            it += 1
        return plan_batches(picks, loose_files=loose)

    def _loose_needs_folder(self, plan: UploadPlan) -> bool:
        return self._target_is_top and any(not b.rel for b in plan.batches)

    def _update_summary(self) -> None:
        plan = self.plan()
        n_files = plan.file_count
        n_folders = len(plan.folders)
        text = (
            f"{_plural(n_files, 'file')} · {format_bytes(plan.size)} · "
            f"{_plural(n_folders, 'folder')} to create or reuse"
        )
        warn = self._loose_needs_folder(plan)
        if warn:
            text += (
                "  —  loose files can't sit at the top of Custom folders: "
                "open a folder first, or untick them"
            )
        self._summary.setText(text)
        self._summary.setStyleSheet(
            f"color:{'#B91C1C' if warn else _MUTED}; font-size:11px;"
        )
        self._ok.setEnabled((n_files > 0 or n_folders > 0) and not warn)

    def _accept(self) -> None:
        plan = self.plan()
        if self._loose_needs_folder(plan) or not (plan.file_count or plan.folders):
            return
        self.accept()

