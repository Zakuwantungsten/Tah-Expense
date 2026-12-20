"""Paperwork → Records — company paper browse, custom folders, multi-upload.

No expense row required. Destinations: Item / Supplier / Separate / Custom.
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

import qtawesome as qta
from PySide6.QtCore import QDate, QEvent, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDateEdit,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QToolTip,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from tahmeed.services.api_client import ApiError
from tahmeed.services.receipt_records_service import (
    create_custom_folder,
    delete_custom_folder,
    export_records_zip_fast,
    list_custom_folders,
    list_destinations,
    list_all_record_files,
    list_record_periods,
    move_custom_folder,
    move_record_files,
    records_zip_stem,
    finalize_record_files,
    rename_custom_folder,
    stage_record_files,
    upload_record_files,
)
from tahmeed.services.records_folder_upload import FOLDER_UPLOAD_CONNECTIONS
from tahmeed.services.receipt_file_cache import prefetch as prefetch_file, row_hints
from tahmeed.services.chunked_transfer import RateMeter, format_bytes, format_eta
from tahmeed.services.receipt_storage_service import trash_receipt_files
from tahmeed.ui.accountant.date_filters import (
    style_calendar_popup,
    sync_calendar_page_to_date,
)
from tahmeed.ui.async_utils import await_blocking, create_task, schedule_coro
from tahmeed.ui.dialogs.confirm_dialog import ask_confirm
from tahmeed.ui.widgets.combo_styles import with_combo_popup
from tahmeed.ui.widgets.feedback_bar import FeedbackBar
from tahmeed.ui.widgets.hover_checks import install_hover_checks
from tahmeed.ui.widgets.loading_overlay import hide_widget_loading, show_widget_loading
from tahmeed.ui.widgets.popup_styles import apply_light_menu, with_light_popups
from tahmeed.ui.widgets.receipt_file_viewer import open_receipt_viewer
from tahmeed.ui.widgets.records_grouping import (
    DEFAULT_GROUPING,
    apply_grouping_to_date_edit,
    combo_grouping,
    grouping_label,
    grouping_path_hint,
    make_grouping_combo,
    remembered_grouping,
    set_combo_grouping,
    upload_file_date,
)
from tahmeed.ui.widgets.upload_busy import UploadBusy, UploadCancelled
from tahmeed.ui.widgets.windows_command_bar import WindowsExplorerChrome

_BG = "#F3F4F6"
_CARD = "#FFFFFF"
_BORDER = "#E5E7EB"
_TEXT = "#111827"
_MUTED = "#6B7280"
_ACCENT = "#0077C5"
_NAVY = "#1B2B4B"
_STRIPE = "#F1F5F9"
_ROW_EVEN = "#FFFFFF"
_ROW_H = 24
_CUT_FADE = "#9CA3AF"
# Files per Trash / re-file request (keeps each request short).
_TRASH_BATCH = 100

_PAGE_SS = f"QWidget {{ background: {_BG}; }}"
_TABLE_SS = with_light_popups(f"""
QTableWidget {{
  background:{_CARD}; border:1px solid {_BORDER}; border-radius:6px;
  gridline-color:#F3F4F6; font-family:\"Segoe UI\"; font-size:12px; color:{_TEXT};
  selection-background-color:#E0F2FE; selection-color:{_TEXT};
  alternate-background-color:{_STRIPE};
}}
QHeaderView::section {{
  background:#F8FAFC; color:{_MUTED}; font-family:\"Segoe UI\"; font-size:11px; font-weight:600;
  border:none; border-bottom:1px solid {_BORDER}; border-right:1px solid #F3F4F6;
  padding:6px 8px;
}}
""")
_FOLDER = "#D97706"
# Kind roots — Windows Explorer nav-pane feel (library / drive icons)
_KIND_ICONS: dict[str, tuple[str, str]] = {
    "custom": ("mdi.folder-star", _FOLDER),
    "item": ("mdi.package-variant-closed", _ACCENT),
    "supplier": ("mdi.truck-outline", "#0F766E"),
    "separate": ("mdi.file-cabinet", "#7C3AED"),
}


def _tree_stylesheet() -> str:
    """Windows Explorer–style nav tree; chevrons from cached qtawesome PNGs."""
    from PySide6.QtWidgets import QApplication

    closed_url = ""
    opened_url = ""
    if QApplication.instance() is not None:
        cache = Path(__file__).resolve().parents[2] / ".cache" / "tree_branch"
        cache.mkdir(parents=True, exist_ok=True)
        closed = cache / "chevron_right.png"
        opened = cache / "chevron_down.png"
        if not closed.exists():
            qta.icon("mdi.chevron-right", color=_MUTED).pixmap(12, 12).save(str(closed))
        if not opened.exists():
            qta.icon("mdi.chevron-down", color=_MUTED).pixmap(12, 12).save(str(opened))
        closed_url = closed.as_posix()
        opened_url = opened.as_posix()

    branch_closed = (
        f'image: url("{closed_url}");' if closed_url else "image: none;"
    )
    branch_open = (
        f'image: url("{opened_url}");' if opened_url else "image: none;"
    )
    # show-decoration-selected:0 + transparent branches kill the Win red/black
    # selection strip that paints in the branch column.
    return with_light_popups(f"""
QTreeWidget {{
  background:{_CARD}; border:1px solid {_BORDER}; border-radius:6px;
  font-size:12px; font-family:\"Segoe UI\"; color:{_TEXT}; outline:none;
  padding:4px 2px;
  show-decoration-selected: 0;
}}
QTreeWidget::item {{
  padding:3px 6px; border-radius:4px; min-height:24px;
  border: none; outline: none;
}}
QTreeWidget::item:selected,
QTreeWidget::item:selected:active,
QTreeWidget::item:selected:!active {{
  background:#E0F2FE; color:{_TEXT};
  border: none; outline: none;
}}
QTreeWidget::item:hover:!selected {{
  background:#F3F4F6;
}}
QTreeWidget::branch {{
  background: transparent; border: none; border-image: none;
}}
QTreeWidget::branch:selected,
QTreeWidget::branch:selected:active {{
  background: transparent; border: none;
}}
QTreeWidget::branch:has-siblings:!adjoins-item,
QTreeWidget::branch:!has-children:!has-siblings:adjoins-item,
QTreeWidget::branch:!has-children:has-siblings:adjoins-item {{
  border-image: none; image: none; background: transparent;
}}
QTreeWidget::branch:has-children:!has-siblings:closed,
QTreeWidget::branch:closed:has-children:has-siblings {{
  border-image: none; background: transparent;
  {branch_closed}
}}
QTreeWidget::branch:open:has-children:!has-siblings,
QTreeWidget::branch:open:has-children:has-siblings {{
  border-image: none; background: transparent;
  {branch_open}
}}
""")
_BTN_GHOST = with_light_popups(f"""
QPushButton {{
  background:{_CARD}; color:{_TEXT}; border:1px solid {_BORDER};
  border-radius:4px; padding:5px 10px; font-weight:600; font-size:12px; font-family:\"Segoe UI\";
}}
QPushButton:hover {{ background:#F8FAFC; }}
QPushButton:disabled {{ color:#9CA3AF; }}
""")
_BTN_PRIMARY = with_light_popups(f"""
QPushButton {{
  background:{_ACCENT}; color:#FFFFFF; border:none;
  border-radius:4px; padding:5px 12px; font-weight:600; font-size:12px; font-family:\"Segoe UI\";
}}
QPushButton:hover {{ background:#005EA3; }}
QPushButton:disabled {{ background:#93C5FD; }}
""")
_CHIP_BASE = """
QPushButton {{
  background:{bg}; color:{fg}; border:1px solid {border};
  border-radius:4px; padding:4px 10px; font-weight:600; font-size:11px; font-family:\"Segoe UI\";
}}
QPushButton:hover {{ background:{hover}; }}
"""
_INPUT_SS = (
    "QLineEdit,QDateEdit{"
    f"font-size:12px; font-family:\"Segoe UI\";color:{_TEXT};"
    f"border:1px solid {_BORDER};border-radius:4px;padding:4px 8px;"
    "background:#FFFFFF;min-height:26px;}"
)

_KINDS: tuple[tuple[str, str, str], ...] = (
    ("custom", "Custom", "mdi.folder-star"),
    ("item", "Items", "mdi.package-variant-closed"),
    ("supplier", "Suppliers", "mdi.truck-outline"),
    ("separate", "Separate", "mdi.file-cabinet"),
)


def _ghost(text: str, icon: str) -> QPushButton:
    btn = QPushButton(text)
    btn.setIcon(qta.icon(icon, color="#374151"))
    btn.setIconSize(QSize(14, 14))
    btn.setCursor(Qt.PointingHandCursor)
    btn.setFixedHeight(28)
    btn.setStyleSheet(_BTN_GHOST)
    return btn


def _primary(text: str, icon: str) -> QPushButton:
    btn = QPushButton(text)
    btn.setIcon(qta.icon(icon, color="#FFFFFF"))
    btn.setIconSize(QSize(14, 14))
    btn.setCursor(Qt.PointingHandCursor)
    btn.setFixedHeight(28)
    btn.setStyleSheet(_BTN_PRIMARY)
    return btn


def _chip_style(selected: bool) -> str:
    if selected:
        return _CHIP_BASE.format(
            bg="#E0F2FE", fg=_ACCENT, border=_ACCENT, hover="#DBEAFE"
        )
    return _CHIP_BASE.format(
        bg=_CARD, fg=_MUTED, border=_BORDER, hover="#F8FAFC"
    )


def _fmt_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.1f} MB"


def _fmt_when(raw: Any) -> str:
    if isinstance(raw, datetime):
        return raw.astimezone().strftime("%Y-%m-%d %H:%M")
    if isinstance(raw, date):
        return raw.isoformat()
    text = str(raw or "").strip()
    if not text:
        return "—"
    if "T" in text:
        return text.replace("T", " ")[:16]
    return text[:16]


def _file_month_key(row: dict[str, Any]) -> str:
    """YYYY-MM from record.file_date, else uploaded_at."""
    rec = row.get("record") if isinstance(row.get("record"), dict) else {}
    filed = str((rec or {}).get("file_date") or "").strip()
    if len(filed) >= 7 and filed[4] == "-":
        return filed[:7]
    raw = row.get("uploaded_at")
    if isinstance(raw, datetime):
        return raw.astimezone().strftime("%Y-%m")
    text = str(raw or "").strip()
    if len(text) >= 7 and text[4] == "-":
        return text[:7]
    return ""


def _month_folder_label(month_key: str) -> str:
    try:
        y, m = month_key.split("-", 1)
        return datetime(int(y), int(m), 1).strftime("%B %Y")
    except (TypeError, ValueError):
        return month_key


def _month_key_from_label(label: str) -> str | None:
    """Inverse of ``_month_folder_label`` for address-bar history restore."""
    text = (label or "").strip()
    if not text:
        return None
    if text.casefold() == "unknown month":
        return "unknown"
    try:
        return datetime.strptime(text, "%B %Y").strftime("%Y-%m")
    except ValueError:
        return None


def _month_short_label(month_key: str) -> str:
    """Explorer folder name for a month: ``2026-09`` → ``09`` (Storage style)."""
    key = (month_key or "").strip()
    if key == "unknown":
        return "Unknown month"
    if len(key) >= 7 and key[4] == "-":
        return key[5:7]
    return key


def _year_label(year_key: str) -> str:
    return "Unknown" if (year_key or "") == "unknown" else str(year_key or "")


def _year_key_from_label(label: str) -> str | None:
    text = (label or "").strip()
    if text.casefold() == "unknown":
        return "unknown"
    if len(text) == 4 and text.isdigit():
        return text
    return None


def _month_key_in_year(year_key: str, label: str) -> str | None:
    """Address segment under a year (``09`` / ``September 2026``) → ``YYYY-MM``."""
    text = (label or "").strip()
    if not text:
        return None
    if text.casefold() == "unknown month":
        return "unknown"
    if text.isdigit() and 1 <= int(text) <= 12 and len(year_key or "") == 4:
        return f"{year_key}-{int(text):02d}"
    return _month_key_from_label(text)


def _year_date_bounds(year_key: str) -> tuple[str, str] | None:
    key = (year_key or "").strip()
    if len(key) != 4 or not key.isdigit():
        return None
    return f"{key}-01-01", f"{key}-12-31"


def _month_date_bounds(month_key: str) -> tuple[str, str] | None:
    """Inclusive YYYY-MM-DD range for a filing month key."""
    import calendar

    key = (month_key or "").strip()
    if len(key) < 7 or key[4] != "-":
        return None
    try:
        y = int(key[:4])
        m = int(key[5:7])
        start = date(y, m, 1)
        end = date(y, m, calendar.monthrange(y, m)[1])
        return start.isoformat(), end.isoformat()
    except ValueError:
        return None


def _period_in_bounds(period_key: str, bounds: tuple[str, str]) -> bool:
    """``YYYY`` / ``YYYY-MM`` / ``YYYY-MM-DD`` period overlaps an ISO day range."""
    key = (period_key or "").strip()
    if not key or key == "unknown":
        return False
    lo, hi = bounds
    return lo[: len(key)] <= key <= hi[: len(key)]


def _day_label(day_key: str) -> str:
    """Explorer folder name for a day: ``2026-12-17`` → ``17``."""
    key = (day_key or "").strip()
    return key[8:10] if len(key) >= 10 else key


def _day_key_in_month(month_key: str, label: str) -> str | None:
    """Address segment under a month (``17``) → ``YYYY-MM-DD``."""
    text = (label or "").strip()
    key = (month_key or "").strip()
    if not (text.isdigit() and len(key) == 7 and key[4] == "-"):
        return None
    try:
        return date(int(key[:4]), int(key[5:7]), int(text)).isoformat()
    except ValueError:
        return None


# Which stored groupings live inside a period folder (and so belong to it
# when the folder is zipped / moved / re-filed / trashed as a whole).
_GROUPINGS_IN = {
    "year": "day,month,year",
    "month": "day,month",
    "day": "day",
}


def _stripe(row: int) -> QColor:
    return QColor(_STRIPE if row % 2 else _ROW_EVEN)


class ReceiptRecordsPanel(QWidget):
    """Accountant Records home under Paperwork."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("ReceiptRecordsPanel")
        self.setStyleSheet(_PAGE_SS)
        self._kind = "custom"
        self._destinations: dict[str, list[dict[str, Any]]] = {
            "custom": [],
            "item": [],
            "supplier": [],
            "separate": [],
        }
        self._selected: dict[str, Any] | None = None  # concrete destination
        # Explorer location inside a destination: Folder > YYYY > MM
        self._year_key: str | None = None  # "YYYY" (or "unknown") when in a year
        self._month_key: str | None = None  # "YYYY-MM" when drilled into a filing month
        self._day_key: str | None = None  # "YYYY-MM-DD" inside a by-date day folder
        # Set while restoring address history so _on_dest_changed keeps the place.
        self._pending_history_loc: (
            tuple[str | None, str | None, str | None] | None
        ) = None
        # Last upload grouping per folder ("item:Diesel" → "year").
        self._groupings: dict[str, str] = {}
        self._load_seq = 0  # drops stale responses when the user clicks fast
        self._files: list[dict[str, Any]] = []
        self._content_rows: list[dict[str, Any]] = []  # folders + files for Explorer pane
        self._loading = False
        self._kind_roots: dict[str, QTreeWidgetItem] = {}
        self._expanded_kinds: set[str] = {"custom"}
        self._clip: dict[str, Any] | None = None
        self._build()
        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=self._clear_clip)
        schedule_coro(self.refresh())

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        self._chrome = WindowsExplorerChrome(
            search_placeholder="Search Records",
            address="Paperwork > Records",
        )
        self._chrome.set_address_icon("mdi.folder-multiple-outline")
        self._chrome.back_clicked.connect(self._nav_back)
        self._chrome.forward_clicked.connect(self._nav_forward)
        self._chrome.up_clicked.connect(self._go_up)
        self._chrome.refresh_clicked.connect(
            lambda: schedule_coro(self.refresh())
        )
        self._chrome.search_submitted.connect(self._run_search_now)
        self._search = self._chrome.search
        # Explorer-style live search: results update as you type (debounced),
        # scoped to the current folder + its subfolders (+ year/month if open).
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(400)
        self._search_timer.timeout.connect(lambda: schedule_coro(self._load_files()))
        self._search.textChanged.connect(self._on_search_text_changed)

        self._cmd = self._chrome.ribbon
        self._cmd.add_button(
            "new", "mdi.plus-circle-outline", "New custom folder",
            lambda: schedule_coro(self._new_custom()),
        )
        self._cmd.add_button(
            "sub", "mdi.folder-pound-outline", "New subfolder",
            lambda: schedule_coro(self._new_custom_subfolder()),
        )
        self._cmd.add_sep()
        self._cmd.add_button(
            "cut", "mdi.content-cut", "Cut", self._clip_cut
        )
        self._cmd.add_button(
            "copy", "mdi.content-copy", "Copy", self._clip_copy
        )
        self._cmd.add_button(
            "paste", "mdi.content-paste", "Paste into current folder",
            lambda: schedule_coro(self._clip_paste()),
        )
        self._cmd.add_button(
            "rename", "mdi.rename-box", "Rename custom folder",
            lambda: schedule_coro(self._rename_custom()),
        )
        up_btn = self._cmd.add_button(
            "upload", "mdi.upload-outline",
            "Upload files or folders… (or drag them onto the file list)",
            color=_ACCENT,
        )
        up_menu = apply_light_menu(QMenu(up_btn))
        up_menu.addAction(
            qta.icon("mdi.file-upload-outline", color=_ACCENT), "Files…",
            lambda: schedule_coro(self._upload()),
        )
        up_menu.addAction(
            qta.icon("mdi.folder-upload-outline", color=_FOLDER),
            "Folder… (keeps its subfolders)",
            lambda: schedule_coro(self._upload_folder()),
        )
        up_btn.setMenu(up_menu)
        up_btn.setPopupMode(QToolButton.InstantPopup)
        self._cmd.add_button(
            "view", "mdi.eye-outline", "View", self._view_selected
        )
        self._cmd.add_button(
            "download", "mdi.zip-box-outline", "Download ZIP",
            lambda: schedule_coro(self._download_pack()),
        )
        self._cmd.add_button(
            "refile", "mdi.calendar-edit", "Change filing month… (fix a wrong File as date)",
            lambda: schedule_coro(self._refile_selected()),
        )
        self._cmd.add_button(
            "moveto", "mdi.folder-move-outline",
            "Move to… (relocate highlighted folders / files to another folder)",
            lambda: schedule_coro(self._move_selected()),
        )
        self._cmd.add_button(
            "delete", "mdi.trash-can-outline",
            "Move highlighted files / months / subfolders to Trash (Del)",
            lambda: schedule_coro(self._toolbar_delete()),
            color="#B91C1C",
        )
        self._cmd.add_sep()
        # Compact date filters sit on the ribbon (same height as icon buttons)
        _RIBBON_DATE = (
            "QDateEdit{"
            f"font-size:11px; font-family:\"Segoe UI\";color:{_TEXT};"
            f"border:1px solid {_BORDER};border-radius:4px;padding:1px 4px;"
            "background:#FFFFFF;min-height:24px;max-height:26px;min-width:96px;}"
        )
        self._cmd.add_label("Group by")
        self._grouping = make_grouping_combo(
            with_combo_popup(
                "QComboBox{"
                f"font-size:11px; font-family:\"Segoe UI\";color:{_TEXT};"
                f"border:1px solid {_BORDER};border-radius:4px;padding:1px 6px;"
                "background:#FFFFFF;min-height:24px;max-height:26px;}"
            )
        )
        self._grouping.setFixedHeight(26)
        self._grouping.setFixedWidth(112)
        self._cmd.add_widget(self._grouping)
        self._cmd.add_label("File as")
        self._file_as = QDateEdit()
        self._file_as.setCalendarPopup(True)
        self._file_as.setDisplayFormat("yyyy-MM-dd")
        self._file_as.setDate(QDate.currentDate())
        self._file_as.setFixedHeight(26)
        self._file_as.setStyleSheet(_RIBBON_DATE)
        self._file_as.setToolTip(
            "Filing month for Upload — controls records/…/YYYY/MM/ on the server.\n"
            "Changing the calendar month updates this date (click a day or flip months)."
        )
        style_calendar_popup(self._file_as)
        sync_calendar_page_to_date(self._file_as)
        self._cmd.add_widget(self._file_as)
        apply_grouping_to_date_edit(self._file_as, DEFAULT_GROUPING)
        self._grouping.currentIndexChanged.connect(
            lambda *_: apply_grouping_to_date_edit(
                self._file_as, combo_grouping(self._grouping)
            )
        )
        # No From/To range: browse by Year → Month folders (like Receipt
        # storage). A range silently hid older years and capped the month list.
        self._cmd.add_stretch()
        self._upload_btn = self._cmd.buttons["upload"]
        self._up_btn = self._chrome.btn_up
        self._new_btn = self._cmd.buttons["new"]
        self._sub_btn = self._cmd.buttons["sub"]
        self._rename_btn = self._cmd.buttons["rename"]
        self._delete_btn = self._cmd.buttons["delete"]
        root.addWidget(self._chrome)

        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        split.addWidget(self._build_rail())
        split.addWidget(self._build_files_pane())
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([300, 720])
        root.addWidget(split, 1)

        self._status = QLabel("")
        self._status.setStyleSheet(
            f"color:{_MUTED}; font-size:11px; font-family:\"Segoe UI\"; background:transparent;"
        )
        root.addWidget(self._status)
        self._sync_upload_enabled()
        self._sync_custom_actions()
        self._sync_records_address(push_history=True)

    def _build_rail(self) -> QWidget:
        rail = QFrame()
        rail.setStyleSheet(
            f"QFrame{{background:{_CARD};border:1px solid {_BORDER};border-radius:8px;}}"
        )
        lay = QVBoxLayout(rail)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        nav_lbl = QLabel("Navigation")
        nav_lbl.setStyleSheet(
            f"color:{_MUTED}; font-weight:600; font-size:11px; font-family:\"Segoe UI\"; background:transparent;"
        )
        lay.addWidget(nav_lbl)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        self._folder_filter = QLineEdit()
        self._folder_filter.setPlaceholderText("Filter folders…")
        self._folder_filter.setClearButtonEnabled(True)
        self._folder_filter.setStyleSheet(_INPUT_SS)
        self._folder_filter.setToolTip(
            "Search folder names. Typing also shows empty folders that match."
        )
        self._folder_filter.textChanged.connect(self._on_folder_filter_changed)
        filter_row.addWidget(self._folder_filter, 1)
        lay.addLayout(filter_row)

        self._show_empty = QCheckBox("Show empty")
        self._show_empty.setChecked(False)
        self._show_empty.setStyleSheet(
            f"QCheckBox{{color:{_MUTED};font-size:11px; font-family:\"Segoe UI\";background:transparent;}}"
        )
        self._show_empty.setToolTip(
            "Off: only folders that already have Records files. "
            "On: full catalog (needed for first upload into an unused item)."
        )
        self._show_empty.toggled.connect(self._on_show_empty_toggled)
        lay.addWidget(self._show_empty)

        self._dest_tree = QTreeWidget()
        self._dest_tree.setStyleSheet(_tree_stylesheet())
        self._dest_tree.setHeaderHidden(True)
        self._dest_tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self._dest_tree.setAnimated(True)
        self._dest_tree.setExpandsOnDoubleClick(True)
        self._dest_tree.setRootIsDecorated(True)
        self._dest_tree.setItemsExpandable(True)
        self._dest_tree.setIndentation(16)
        self._dest_tree.setIconSize(QSize(18, 18))
        self._dest_tree.setUniformRowHeights(True)
        self._dest_tree.setAllColumnsShowFocus(False)
        self._dest_tree.setFrameShape(QFrame.NoFrame)
        self._dest_tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self._dest_tree.customContextMenuRequested.connect(self._dest_context_menu)
        self._dest_tree.currentItemChanged.connect(self._on_dest_changed)
        self._dest_tree.itemExpanded.connect(self._on_kind_expanded)
        self._dest_tree.itemCollapsed.connect(self._on_kind_collapsed)
        lay.addWidget(self._dest_tree, 1)
        self._sync_custom_actions()
        return rail

    def _build_files_pane(self) -> QWidget:
        pane = QFrame()
        pane.setStyleSheet(
            f"QFrame{{background:{_CARD};border:1px solid {_BORDER};border-radius:8px;}}"
        )
        lay = QVBoxLayout(pane)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        self._dest_hint = QLabel("")
        self._dest_hint.hide()

        self._table = QTableWidget(0, 7)
        self._table.setHorizontalHeaderLabels(
            ["Name", "Type", "Status", "Filed", "Destination", "Note", "Size"]
        )
        self._table.setStyleSheet(_TABLE_SS)
        self._table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        self._table.setShowGrid(False)
        self._table.setFocusPolicy(Qt.StrongFocus)
        self._table.setContextMenuPolicy(Qt.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._table_context_menu)
        self._table.verticalHeader().setVisible(False)
        self._table.horizontalHeader().setStretchLastSection(False)
        self._table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self._table.setColumnWidth(1, 160)
        self._table.setColumnWidth(2, 100)
        self._table.setColumnWidth(3, 110)
        self._table.setColumnWidth(4, 100)
        self._table.setColumnWidth(5, 140)
        self._table.setColumnWidth(6, 72)
        self._table.cellDoubleClicked.connect(self._on_content_double_clicked)
        # Highlighting one file archives it quietly so View opens instantly.
        self._prefetch_timer = QTimer(self)
        self._prefetch_timer.setSingleShot(True)
        self._prefetch_timer.setInterval(150)
        self._prefetch_timer.timeout.connect(self._prefetch_highlighted)
        self._table.itemSelectionChanged.connect(self._prefetch_timer.start)
        # Windows 11 style: tick boxes appear on hover → bulk select by mouse.
        self._hover_checks = install_hover_checks(self._table)
        QShortcut(
            QKeySequence(Qt.Key_Delete),
            self._table,
            activated=lambda: schedule_coro(self._toolbar_delete()),
        )
        # Drag files and folders from Explorer straight onto the list.
        self._table.setAcceptDrops(True)
        self._table.viewport().setAcceptDrops(True)
        self._table.viewport().installEventFilter(self)
        lay.addWidget(self._build_banner())
        lay.addWidget(self._table, 1)
        self._sync_upload_enabled()
        self._sync_custom_actions()
        return pane

    def _build_banner(self) -> FeedbackBar:
        """Result bar after Trash / re-file / move, with Undo."""
        self._banner = FeedbackBar(self)
        return self._banner

    # ── Kind / destination selection ──────────────────────────────────────

    def _on_kind(self, kind: str) -> None:
        """Select a kind root in the nav tree (All for that group)."""
        self._kind = kind
        self._expanded_kinds.add(kind)
        root = self._kind_roots.get(kind)
        if root is not None:
            root.setExpanded(True)
            self._dest_tree.setCurrentItem(root)
            return
        self._populate_dest_tree()
        root = self._kind_roots.get(kind)
        if root is not None:
            self._dest_tree.setCurrentItem(root)

    def _make_tree_item(self, data: dict[str, Any], *, label: str) -> QTreeWidgetItem:
        item = QTreeWidgetItem([label])
        tip = str(data.get("display_label") or label)
        count = int(data.get("file_count") or 0)
        if not data.get("_kind_root") and not data.get("_all") and count > 0:
            tip = f"{tip} · {count} file(s)"
        item.setToolTip(0, tip)
        item.setData(0, Qt.UserRole, data)
        if data.get("_kind_root"):
            icon_name, color = _KIND_ICONS.get(
                str(data.get("kind") or ""), ("mdi.folder", _FOLDER)
            )
            item.setIcon(0, qta.icon(icon_name, color=color))
        else:
            item.setIcon(0, qta.icon("mdi.folder", color=_FOLDER))
        return item

    def _folder_filter_text(self) -> str:
        return self._folder_filter.text().strip().casefold()

    def _include_empty_folders(self) -> bool:
        # Typing a filter also surfaces empty matches so first-time upload works.
        return self._show_empty.isChecked() or bool(self._folder_filter_text())

    def _row_matches_filter(self, row: dict[str, Any], needle: str) -> bool:
        if not needle:
            return True
        hay = " ".join(
            str(row.get(k) or "")
            for k in ("label", "ref_key", "display_label", "slug")
        ).casefold()
        path = " ".join(str(x) for x in (row.get("path_labels") or [])).casefold()
        return needle in hay or needle in path

    def _visible_dest_rows(self, kind: str | None = None) -> list[dict[str, Any]]:
        """Destinations for the left tree / Explorer folder rows."""
        kind = kind or self._kind
        rows = list(self._destinations.get(kind) or [])
        needle = self._folder_filter_text()
        include_empty = self._include_empty_folders()

        if kind == "custom":
            # Always list custom folders (even empty) so right-click Rename/Delete works.
            by_id = {
                str(r.get("id") or ""): r for r in rows if str(r.get("id") or "")
            }
            keep: set[str] = set()
            for row in rows:
                fid = str(row.get("id") or "")
                if not fid:
                    continue
                if not self._row_matches_filter(row, needle):
                    continue
                keep.add(fid)
                parent_id = str(row.get("parent_id") or "")
                while parent_id and parent_id in by_id:
                    if parent_id in keep:
                        break
                    keep.add(parent_id)
                    parent_id = str(by_id[parent_id].get("parent_id") or "")
            return [
                {**r, "kind": "custom"}
                for r in rows
                if str(r.get("id") or "") in keep
            ]

        out: list[dict[str, Any]] = []
        for row in rows:
            count = int(row.get("file_count") or 0)
            if not include_empty and count <= 0:
                continue
            if not self._row_matches_filter(row, needle):
                continue
            out.append({**row, "kind": kind})
        return out

    def _on_folder_filter_changed(self, _text: str = "") -> None:
        self._populate_dest_tree()
        schedule_coro(self._load_files())

    def _on_show_empty_toggled(self, _checked: bool = False) -> None:
        self._populate_dest_tree()
        schedule_coro(self._load_files())

    def _on_kind_expanded(self, item: QTreeWidgetItem) -> None:
        data = item.data(0, Qt.UserRole) or {}
        if data.get("_kind_root"):
            self._expanded_kinds.add(str(data.get("kind") or ""))

    def _on_kind_collapsed(self, item: QTreeWidgetItem) -> None:
        data = item.data(0, Qt.UserRole) or {}
        if data.get("_kind_root"):
            self._expanded_kinds.discard(str(data.get("kind") or ""))

    def _add_custom_children(
        self, parent: QTreeWidgetItem, visible: list[dict[str, Any]]
    ) -> None:
        by_id: dict[str, dict[str, Any]] = {}
        for row in visible:
            fid = str(row.get("id") or "")
            if fid:
                by_id[fid] = row
        nodes: dict[str, QTreeWidgetItem] = {}
        pending = list(visible)
        guard = 0
        while pending and guard < len(visible) + 5:
            guard += 1
            next_pending: list[dict[str, Any]] = []
            for row in pending:
                fid = str(row.get("id") or "")
                if not fid:
                    continue
                parent_id = str(row.get("parent_id") or "")
                leaf = str(row.get("label") or row.get("ref_key") or "Untitled")
                data = {**row, "kind": "custom", "_all": False}
                node = self._make_tree_item(data, label=leaf)
                if parent_id and parent_id in nodes:
                    nodes[parent_id].addChild(node)
                    nodes[fid] = node
                elif not parent_id or parent_id not in by_id:
                    parent.addChild(node)
                    nodes[fid] = node
                else:
                    next_pending.append(row)
            if len(next_pending) == len(pending):
                for row in next_pending:
                    fid = str(row.get("id") or "")
                    if not fid or fid in nodes:
                        continue
                    leaf = str(row.get("label") or row.get("ref_key") or "Untitled")
                    node = self._make_tree_item(
                        {**row, "kind": "custom", "_all": False}, label=leaf
                    )
                    parent.addChild(node)
                    nodes[fid] = node
                break
            pending = next_pending

    def _populate_dest_tree(self) -> None:
        tree = self._dest_tree
        prev_kind = self._kind
        prev_selected = dict(self._selected) if self._selected else None
        tree.blockSignals(True)
        tree.clear()
        self._kind_roots = {}

        total_shown = 0
        total_all = 0
        with_files_all = 0

        for key, label, _icon in _KINDS:
            all_rows = list(self._destinations.get(key) or [])
            visible = self._visible_dest_rows(key)
            with_files = sum(1 for r in all_rows if int(r.get("file_count") or 0) > 0)
            total_shown += len(visible)
            total_all += len(all_rows)
            with_files_all += with_files

            root = self._make_tree_item(
                {
                    "_kind_root": True,
                    "_all": True,
                    "kind": key,
                    "file_count": with_files,
                },
                label=f"{label}  ({with_files})",
            )
            if key == "custom":
                self._add_custom_children(root, visible)
            else:
                for row in visible:
                    leaf = str(row.get("label") or row.get("ref_key") or "Untitled")
                    node = self._make_tree_item(
                        {**row, "kind": key, "_all": False}, label=leaf
                    )
                    root.addChild(node)

            tree.addTopLevelItem(root)
            self._kind_roots[key] = root
            if visible and (key in self._expanded_kinds or key == prev_kind):
                root.setExpanded(True)

        tree.blockSignals(False)

        # Restore selection
        if prev_selected:
            self._reselect(prev_selected)
        else:
            root = self._kind_roots.get(prev_kind) or next(
                iter(self._kind_roots.values()), None
            )
            if root is not None:
                tree.setCurrentItem(root)

        needle = self._folder_filter_text()
        if needle:
            self._status.setText(
                f"{total_shown} folder(s) match “{self._folder_filter.text().strip()}”"
                f" · {with_files_all} with files · {total_all} total"
            )
        elif self._show_empty.isChecked():
            self._status.setText(
                f"{total_shown} folder(s) · {with_files_all} with files · {total_all} total"
            )
        else:
            self._status.setText(
                f"{total_shown} with files · {total_all} total"
                + (
                    " · turn on Show empty for the full catalog"
                    if total_all > total_shown
                    else ""
                )
            )

    def _on_dest_changed(
        self,
        current: QTreeWidgetItem | None,
        _previous: QTreeWidgetItem | None,
    ) -> None:
        # History restore may ask us to keep a year / filing-month drill-in.
        pending = self._pending_history_loc
        self._pending_history_loc = None
        self._year_key, self._month_key, self._day_key = (
            pending if pending else (None, None, None)
        )
        if pending is None:
            # Explorer clears the search box when you move to another folder.
            self._clear_search_silently()
        if current is None:
            self._selected = None
        else:
            data = current.data(0, Qt.UserRole) or {}
            kind = str(data.get("kind") or self._kind)
            if kind in {"custom", "item", "supplier", "separate"}:
                self._kind = kind
            if data.get("_kind_root") or data.get("_all"):
                self._selected = None
            else:
                self._selected = dict(data)
                # Picking a folder pre-selects the grouping it was last used with.
                set_combo_grouping(
                    self._grouping,
                    remembered_grouping(self._groupings, self._kind, self._selected),
                )
                # Expand parent kind when diving into a folder
                parent = current.parent()
                while parent is not None:
                    pdata = parent.data(0, Qt.UserRole) or {}
                    if pdata.get("_kind_root"):
                        parent.setExpanded(True)
                        self._expanded_kinds.add(str(pdata.get("kind") or ""))
                        break
                    parent = parent.parent()
        self._update_dest_hint()
        self._sync_upload_enabled()
        self._sync_custom_actions()
        schedule_coro(self._load_files())

    def _records_address(self) -> str:
        kind_label = next((lab for k, lab, _ in _KINDS if k == self._kind), self._kind)
        parts = ["Paperwork", "Records", kind_label]
        if self._selected:
            name = (
                self._selected.get("display_label")
                or self._selected.get("label")
                or self._selected.get("ref_key")
                or ""
            )
            if name:
                parts.append(str(name))
            if self._year_key:
                parts.append(_year_label(self._year_key))
                if self._month_key:
                    parts.append(_month_short_label(self._month_key))
                    if self._day_key:
                        parts.append(_day_label(self._day_key))
        else:
            parts.append("All")
        return " > ".join(parts)

    def _location_name(self) -> str:
        """Name of the folder the user is "in" (for the search placeholder)."""
        if self._day_key:
            return _day_label(self._day_key)
        if self._month_key:
            return _month_short_label(self._month_key)
        if self._year_key:
            return _year_label(self._year_key)
        if self._selected:
            return self._current_folder_name()
        return next((lab for k, lab, _ in _KINDS if k == self._kind), "Records")

    def _sync_records_address(self, *, push_history: bool = True) -> None:
        if not hasattr(self, "_chrome"):
            return
        self._chrome.set_address(self._records_address(), push_history=push_history)
        self._chrome.set_search_placeholder(f"Search {self._location_name()}")
        self._sync_up_enabled()

    # ── Search (Explorer-style, scoped to current location + subfolders) ──

    def _on_search_text_changed(self, text: str) -> None:
        if not text.strip():
            # Cleared (✕ or backspace): go straight back to the folder view.
            self._search_timer.stop()
            schedule_coro(self._load_files())
            return
        self._search_timer.start()

    def _run_search_now(self, _q: str = "") -> None:
        self._search_timer.stop()
        schedule_coro(self._load_files())

    def _clear_search_silently(self) -> None:
        if not hasattr(self, "_search") or not self._search.text():
            return
        self._search_timer.stop()
        self._search.blockSignals(True)
        self._search.clear()
        self._search.blockSignals(False)

    def _update_dest_hint(self) -> None:
        if hasattr(self, "_dest_hint") and self._dest_hint.isVisible():
            kind_label = next((lab for k, lab, _ in _KINDS if k == self._kind), self._kind)
            if self._selected:
                name = (
                    self._selected.get("display_label")
                    or self._selected.get("label")
                    or self._selected.get("ref_key")
                    or ""
                )
                self._dest_hint.setText(f"{kind_label} · {name}")
            else:
                self._dest_hint.setText(f"{kind_label} · All")
        self._sync_records_address(push_history=True)

    def _sync_up_enabled(self) -> None:
        can_up = False
        if self._month_key or self._year_key:
            can_up = True
        elif self._kind == "custom" and self._selected:
            if self._selected.get("parent_id") or self._selected.get("id"):
                can_up = True
        elif self._selected is not None:
            can_up = True
        if hasattr(self, "_chrome"):
            self._chrome.set_nav_enabled(up=can_up)
        elif hasattr(self, "_up_btn"):
            self._up_btn.setEnabled(can_up)

    def _nav_back(self) -> None:
        if not hasattr(self, "_chrome"):
            return
        path = self._chrome.history_back()
        if path:
            self._apply_address_path(path)

    def _nav_forward(self) -> None:
        if not hasattr(self, "_chrome"):
            return
        path = self._chrome.history_forward()
        if path:
            self._apply_address_path(path)

    def _find_dest_by_name(self, kind: str, name: str) -> dict[str, Any] | None:
        needle = (name or "").strip().casefold()
        if not needle:
            return None
        for row in self._destinations.get(kind) or []:
            labels = (
                str(row.get("display_label") or ""),
                str(row.get("label") or ""),
                str(row.get("ref_key") or ""),
            )
            if any(lab.strip().casefold() == needle for lab in labels if lab.strip()):
                return {**row, "kind": kind}
        return None

    def _current_folder_name(self) -> str:
        if not self._selected:
            return "All"
        return str(
            self._selected.get("display_label")
            or self._selected.get("label")
            or self._selected.get("ref_key")
            or "All"
        )

    def _apply_address_path(self, path: str) -> None:
        """Restore kind / folder / month from an address-bar history entry."""
        parts = [p.strip() for p in path.split(">") if p.strip()]
        # Paperwork > Records > Custom > Covernotes > August 2026
        kind_key = self._kind
        if len(parts) >= 3:
            kind_label = parts[2]
            for key, lab, _ in _KINDS:
                if lab.casefold() == kind_label.casefold():
                    kind_key = key
                    break

        # Paperwork > Records > Custom > Covernotes > 2026 > 09
        folder_name = parts[3] if len(parts) >= 4 else "All"
        year_label = parts[4] if len(parts) >= 5 else ""
        month_label = parts[5] if len(parts) >= 6 else ""
        day_label = parts[6] if len(parts) >= 7 else ""
        target_year = _year_key_from_label(year_label) if year_label else None
        target_month: str | None = None
        target_day: str | None = None
        if target_year and month_label:
            target_month = _month_key_in_year(target_year, month_label)
            if target_month and day_label:
                target_day = _day_key_in_month(target_month, day_label)
        elif year_label and not target_year:
            # Older "… > September 2026" history entries
            target_month = _month_key_from_label(year_label)
            if target_month:
                target_year = (
                    "unknown" if target_month == "unknown" else target_month[:4]
                )
        want_all = folder_name.casefold() == "all" or not folder_name.strip()
        target_loc = (target_year, target_month, target_day)

        same_kind = kind_key == self._kind
        same_folder = same_kind and (
            (want_all and self._selected is None)
            or (
                not want_all
                and self._selected is not None
                and self._current_folder_name().casefold() == folder_name.casefold()
            )
        )

        chrome = self._chrome
        chrome._suppress_hist = True
        try:
            self._kind = kind_key
            self._expanded_kinds.add(kind_key)
            root = self._kind_roots.get(kind_key)
            if root is not None:
                root.setExpanded(True)

            if same_folder:
                # Tree selection unchanged — currentItemChanged will not fire.
                self._year_key, self._month_key, self._day_key = target_loc
                self._sync_records_address(push_history=False)
                self._sync_up_enabled()
                schedule_coro(self._load_files())
                return

            # Stash year/month so _on_dest_changed does not wipe them before load.
            self._pending_history_loc = target_loc if not want_all else None

            if want_all:
                if root is not None:
                    self._dest_tree.setCurrentItem(root)
                else:
                    self._pending_history_loc = None
                    self._selected = None
                    self._year_key = self._month_key = self._day_key = None
                    schedule_coro(self._load_files())
            else:
                hit = self._find_dest_by_name(kind_key, folder_name)
                if hit:
                    self._reselect(hit)
                elif root is not None:
                    self._pending_history_loc = None
                    self._dest_tree.setCurrentItem(root)
                else:
                    self._pending_history_loc = None
                    self._selected = None
                    self._year_key = self._month_key = self._day_key = None
                    schedule_coro(self._load_files())

            self._sync_records_address(push_history=False)
            self._sync_up_enabled()
        finally:
            chrome._suppress_hist = False
            self._pending_history_loc = None

    def _child_folders(self) -> list[dict[str, Any]]:
        """Folders shown inside the current Explorer location."""
        rows = self._visible_dest_rows()
        if self._kind == "custom":
            if self._selected and self._selected.get("id"):
                parent_id = str(self._selected["id"])
                return [
                    {**r, "kind": "custom", "_all": False}
                    for r in rows
                    if str(r.get("parent_id") or "") == parent_id
                ]
            # All: root custom folders only
            return [
                {**r, "kind": "custom", "_all": False}
                for r in rows
                if not r.get("parent_id")
            ]
        # Item / supplier / separate — All shows each destination as a folder;
        # inside a destination there are no nested folders.
        if self._selected is None:
            return [{**r, "kind": self._kind, "_all": False} for r in rows]
        return []

    def _sync_custom_actions(self) -> None:
        is_custom = self._kind == "custom"
        has_sel = bool(self._selected and self._selected.get("id"))
        if hasattr(self, "_new_btn"):
            self._new_btn.setEnabled(is_custom)
            self._sub_btn.setEnabled(is_custom and has_sel)
            self._rename_btn.setEnabled(is_custom and has_sel)
        if hasattr(self, "_cmd"):
            self._cmd.set_enabled(
                "paste", bool(self._clip and self._clip.get("files"))
            )

    def _sync_upload_enabled(self) -> None:
        if hasattr(self, "_upload_btn"):
            # Custom: folders can also go in at the top level (no selection).
            self._upload_btn.setEnabled(
                self._selected is not None or self._kind == "custom"
            )

    def _dest_context_menu(self, pos) -> None:
        """Windows-style folder command menu for any Navigation tree node."""
        item = self._dest_tree.itemAt(pos)
        if item is None:
            return
        QToolTip.hideText()
        self._dest_tree.setCurrentItem(item)
        data = dict(item.data(0, Qt.UserRole) or {})
        kind = str(data.get("kind") or self._kind or "")
        is_root = bool(data.get("_kind_root") or data.get("_all"))
        is_custom_folder = kind == "custom" and not is_root and bool(data.get("id"))
        is_custom_root = kind == "custom" and is_root
        has_custom_sel = bool(self._selected and self._selected.get("id"))

        menu = apply_light_menu(QMenu(self))
        open_act = menu.addAction("Open")
        open_act.setIcon(qta.icon("mdi.folder-open-outline", color=_TEXT))
        refresh_act = menu.addAction("Refresh")
        refresh_act.setIcon(qta.icon("mdi.refresh", color=_TEXT))
        upload_act = menu.addAction("Upload files…")
        upload_act.setIcon(qta.icon("mdi.upload-outline", color=_TEXT))
        upload_act.setEnabled(not is_root and self._selected is not None)
        zip_act = menu.addAction("Download ZIP")
        zip_act.setIcon(qta.icon("mdi.zip-box-outline", color=_TEXT))
        zip_act.setEnabled(True)

        new_act = sub_act = rename_act = delete_act = move_act = refile_act = None
        if is_custom_root or is_custom_folder:
            menu.addSeparator()
            new_act = menu.addAction("New folder…")
            new_act.setIcon(qta.icon("mdi.folder-plus-outline", color=_TEXT))
            sub_act = menu.addAction("New subfolder…")
            sub_act.setIcon(qta.icon("mdi.folder-pound-outline", color=_TEXT))
            sub_act.setEnabled(is_custom_folder or has_custom_sel)
            menu.addSeparator()
            rename_act = menu.addAction("Rename…")
            rename_act.setIcon(qta.icon("mdi.rename-box", color=_TEXT))
            rename_act.setEnabled(is_custom_folder)
            move_act = menu.addAction("Move to…")
            move_act.setIcon(qta.icon("mdi.folder-move-outline", color=_TEXT))
            move_act.setEnabled(is_custom_folder)
            refile_act = menu.addAction("Change filing month…")
            refile_act.setIcon(qta.icon("mdi.calendar-edit", color=_TEXT))
            refile_act.setEnabled(is_custom_folder)
            menu.addSeparator()
            delete_act = menu.addAction("Move to Trash…")
            delete_act.setIcon(qta.icon("mdi.delete-outline", color=_TEXT))
            delete_act.setEnabled(is_custom_folder)

        chosen = menu.exec(self._dest_tree.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen == open_act:
            schedule_coro(self._load_files())
        elif chosen == refresh_act:
            schedule_coro(self.refresh())
        elif chosen == upload_act:
            schedule_coro(self._upload())
        elif chosen == zip_act:
            schedule_coro(self._download_pack())
        elif new_act is not None and chosen == new_act:
            schedule_coro(self._new_custom())
        elif sub_act is not None and chosen == sub_act:
            schedule_coro(self._new_custom_subfolder())
        elif rename_act is not None and chosen == rename_act:
            schedule_coro(self._rename_custom())
        elif delete_act is not None and chosen == delete_act:
            schedule_coro(self._delete_custom())
        elif move_act is not None and chosen == move_act:
            schedule_coro(self._move_tree_folder())
        elif refile_act is not None and chosen == refile_act:
            schedule_coro(self._refile_folders([dict(self._selected or {})]))

    def _table_context_menu(self, pos) -> None:
        index = self._table.indexAt(pos)
        if index.isValid():
            self._table.selectRow(index.row())
        rows = self._selected_content_rows()
        menu = apply_light_menu(QMenu(self))
        open_act = menu.addAction("Open")
        open_act.setIcon(qta.icon("mdi.folder-open-outline", color=_TEXT))
        view_act = menu.addAction("View")
        view_act.setIcon(qta.icon("mdi.eye-outline", color=_TEXT))
        zip_act = menu.addAction("Download ZIP")
        zip_act.setIcon(qta.icon("mdi.zip-box-outline", color=_TEXT))
        menu.addSeparator()
        if self._kind == "custom":
            new_act = menu.addAction("New folder…")
            new_act.setIcon(qta.icon("mdi.folder-plus-outline", color=_TEXT))
            sub_act = menu.addAction("New subfolder…")
            sub_act.setIcon(qta.icon("mdi.folder-pound-outline", color=_TEXT))
            sub_act.setEnabled(bool(self._selected and self._selected.get("id")))
            rename_act = menu.addAction("Rename…")
            rename_act.setEnabled(bool(self._selected and self._selected.get("id")))
            # Explicit: this deletes the folder you are IN, not the highlight.
            del_folder_act = menu.addAction(
                f"Delete this whole folder “{self._current_folder_name()}”…"
            )
            del_folder_act.setEnabled(bool(self._selected and self._selected.get("id")))
            menu.addSeparator()
        else:
            new_act = sub_act = rename_act = del_folder_act = None
        cut_act = menu.addAction("Cut")
        cut_act.setIcon(qta.icon("mdi.content-cut", color=_TEXT))
        copy_act = menu.addAction("Copy")
        copy_act.setIcon(qta.icon("mdi.content-copy", color=_TEXT))
        paste_act = menu.addAction("Paste")
        paste_act.setIcon(qta.icon("mdi.content-paste", color=_TEXT))
        menu.addSeparator()
        move_act = menu.addAction("Move to…")
        move_act.setIcon(qta.icon("mdi.folder-move-outline", color=_TEXT))
        refile_act = menu.addAction("Change filing month…")
        refile_act.setIcon(qta.icon("mdi.calendar-edit", color=_TEXT))
        trash_act = menu.addAction("Move to Trash")
        trash_act.setIcon(qta.icon("mdi.delete-outline", color=_TEXT))
        folder_rows = [r for r in rows if r.get("_row_kind") == "folder"]
        year_rows = [r for r in rows if r.get("_row_kind") == "year"]
        month_rows = [r for r in rows if r.get("_row_kind") == "month"]
        day_rows = [r for r in rows if r.get("_row_kind") == "day"]
        file_rows = [r for r in rows if r.get("_row_kind") == "file"]
        # A day folder acts like a month folder for refile / move / ZIP.
        month_rows = month_rows + day_rows
        open_act.setEnabled(bool(rows))
        view_act.setEnabled(bool(file_rows or year_rows or month_rows or folder_rows))
        zip_act.setEnabled(
            bool(folder_rows or year_rows or month_rows or file_rows or self._selected)
        )
        cut_act.setEnabled(bool(file_rows))
        copy_act.setEnabled(bool(file_rows))
        paste_act.setEnabled(bool(self._clip and self._clip.get("files")))
        trash_act.setEnabled(bool(rows))
        custom_folders = self._kind == "custom" and bool(folder_rows)
        refile_act.setEnabled(bool(file_rows or month_rows or year_rows or custom_folders))
        move_act.setEnabled(bool(file_rows or month_rows or year_rows or custom_folders))
        chosen = menu.exec(self._table.viewport().mapToGlobal(pos))
        if chosen == open_act:
            if folder_rows:
                self._open_folder(folder_rows[0].get("folder") or {})
            elif year_rows:
                self._open_year(str(year_rows[0].get("year_key") or ""))
            elif day_rows:
                self._open_day(str(day_rows[0].get("day_key") or ""))
            elif month_rows:
                self._open_month(str(month_rows[0].get("month_key") or ""))
            elif file_rows:
                self._view_selected()
        elif chosen == view_act:
            self._view_selected()
        elif chosen == zip_act:
            schedule_coro(
                self._download_pack_from_rows(
                    folder_rows=folder_rows,
                    year_rows=year_rows,
                    month_rows=month_rows,
                )
            )
        elif new_act is not None and chosen == new_act:
            schedule_coro(self._new_custom())
        elif sub_act is not None and chosen == sub_act:
            schedule_coro(self._new_custom_subfolder())
        elif rename_act is not None and chosen == rename_act:
            schedule_coro(self._rename_custom())
        elif del_folder_act is not None and chosen == del_folder_act:
            schedule_coro(self._delete_custom())
        elif chosen == cut_act:
            self._clip_cut()
        elif chosen == copy_act:
            self._clip_copy()
        elif chosen == paste_act:
            schedule_coro(self._clip_paste())
        elif chosen == trash_act:
            schedule_coro(self._delete_rows(rows))
        elif chosen == refile_act:
            schedule_coro(self._refile_selected())
        elif chosen == move_act:
            schedule_coro(self._move_selected(rows))

    def _selected_content_rows(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        seen: set[int] = set()
        for item in self._table.selectedItems():
            data = item.data(Qt.UserRole)
            if not isinstance(data, dict):
                continue
            key = id(data)
            if key in seen:
                continue
            seen.add(key)
            rows.append(data)
        return rows

    # ── Delete / Trash: acts on what is highlighted, never the open folder ──

    async def _expand_rows(
        self, rows: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
        """Highlighted rows → (files, subfolders, human summary lines).

        Month / year rows expand to every file filed there (all pages).
        """
        files: dict[str, dict[str, Any]] = {}
        folders: list[dict[str, Any]] = []
        lines: list[str] = []
        scope = self._scope_filters()
        loose = 0
        for row in rows:
            kind = row.get("_row_kind")
            if kind == "file":
                fid = str(row.get("id") or "")
                if fid and fid not in files:
                    files[fid] = next(
                        (f for f in self._files if str(f.get("id") or "") == fid),
                        {"id": fid},
                    )
                    loose += 1
            elif kind in ("month", "year", "day"):
                key = str(
                    row.get("day_key") or row.get("month_key") or row.get("year_key") or ""
                )
                if kind == "day":
                    bounds = (key, key) if len(key) >= 10 else None
                    label = key
                elif kind == "month":
                    bounds = _month_date_bounds(key)
                    label = (
                        _month_folder_label(key) if key != "unknown" else "Unknown month"
                    )
                else:
                    bounds = _year_date_bounds(key)
                    label = _year_label(key)
                if bounds:
                    # Only what lives inside that folder (a year-grouped file
                    # dated in March is not inside the 03 month folder).
                    got = await list_all_record_files(
                        date_from=bounds[0],
                        date_to=bounds[1],
                        grouping=_GROUPINGS_IN[kind],
                        **scope,
                    )
                else:
                    got = [
                        r for r in await list_all_record_files(**scope)
                        if not _file_month_key(r)
                    ]
                for f in got:
                    files.setdefault(str(f.get("id") or ""), f)
                lines.append(f"{label} — {len(got)} file(s)")
            elif kind == "folder":
                folder = dict(row.get("folder") or {})
                if folder.get("id"):
                    folders.append(folder)
                    lines.append(
                        f"Folder “{folder.get('label') or folder.get('display_label')}” "
                        f"and everything in it — {int(folder.get('file_count') or 0)} file(s)"
                    )
        if loose:
            lines.insert(0, f"{loose} selected file(s)")
        files.pop("", None)
        return list(files.values()), folders, lines

    async def _toolbar_delete(self) -> None:
        rows = self._selected_content_rows()
        if not rows:
            QMessageBox.information(
                self,
                "Move to Trash",
                "Highlight the files, month, year or subfolder you want to delete "
                "first (tick their boxes for several).\n\nTo delete the whole "
                f"“{self._current_folder_name()}” folder, right-click it in the "
                "folder tree on the left → Delete folder…",
            )
            return
        await self._delete_rows(rows)

    async def _delete_rows(self, rows: list[dict[str, Any]]) -> None:
        show_widget_loading(self._table, "Counting…")
        try:
            files, folders, lines = await self._expand_rows(rows)
        except Exception as exc:
            QMessageBox.critical(self, "Move to Trash", f"Could not list files:\n{exc}")
            return
        finally:
            hide_widget_loading(self._table)
        if not files and not folders:
            QMessageBox.information(self, "Move to Trash", "Nothing to delete there.")
            return
        here = self._current_folder_name() if self._selected else ""
        body = "\n".join(f"• {line}" for line in lines)
        if here:
            body += f"\n\n“{here}” itself stays."
        body += " Everything can be restored from Paperwork → Trash."
        n_files = len(files) + sum(int(f.get("file_count") or 0) for f in folders)
        if not ask_confirm(
            self,
            title="Move to Trash",
            heading=f"Move {n_files} file(s) to Trash?",
            body=body,
            accept_label="Move to Trash",
            destructive=True,
        ):
            return
        await self._run_trash(files=files, folders=folders, source=here or "Records")

    async def _run_trash(
        self,
        *,
        files: list[dict[str, Any]],
        folders: list[dict[str, Any]],
        source: str,
        leave_folder: bool = False,
    ) -> None:
        """Trash files + cascade-delete folders with the transfer window, then
        offer Undo."""
        from tahmeed.services.chunked_transfer import TransferProgress

        total_files = len(files) + sum(int(f.get("file_count") or 0) for f in folders)
        total_bytes = sum(int(f.get("size") or 0) for f in files) + sum(
            int(f.get("total_size") or 0) for f in folders
        )
        trashed_ids: list[str] = []
        folder_ids: list[str] = []
        error: Exception | None = None
        with UploadBusy(self, "Moving to Trash…", title="Move to Trash") as busy:
            progress = TransferProgress(
                bytes_total=total_bytes,
                files_total=max(1, total_files),
                on_progress=busy.transfer_callback(
                    verb="Moving to Trash", destination=f"Trash (from {source})"
                ),
            )
            progress.emit(force=True)
            try:
                for start in range(0, len(files), _TRASH_BATCH):
                    batch = files[start : start + _TRASH_BATCH]
                    ids = [str(f.get("id") or "") for f in batch]
                    await trash_receipt_files(ids)
                    trashed_ids.extend(ids)
                    progress.add_bytes(
                        sum(int(f.get("size") or 0) for f in batch),
                        current=str(batch[-1].get("original_filename") or ""),
                    )
                    for f in batch:
                        progress.file_finished(str(f.get("original_filename") or ""))
                for folder in folders:
                    label = str(folder.get("label") or folder.get("display_label") or "")
                    progress.set_phase("uploading", current=f"Folder {label}")
                    await delete_custom_folder(str(folder["id"]), cascade=True)
                    folder_ids.append(str(folder["id"]))
                    progress.add_bytes(int(folder.get("total_size") or 0), current=label)
                    for _ in range(int(folder.get("file_count") or 0)):
                        progress.file_finished(label)
                progress.set_phase("done")
            except Exception as exc:  # keep what already went to Trash undoable
                error = exc
        if leave_folder:
            self._selected = None
        await self.refresh()
        done = len(trashed_ids) + sum(
            int(f.get("file_count") or 0) for f in folders if str(f["id"]) in folder_ids
        )
        if error is not None:
            QMessageBox.warning(
                self,
                "Move to Trash",
                f"Stopped after {done} of {total_files} file(s):\n{error}\n\n"
                "What was already moved can be restored with Undo or from Trash.",
            )
        if trashed_ids or folder_ids:
            what = f"Moved {done} file(s)"
            if folder_ids:
                what += f" and {len(folder_ids)} folder(s)"
            self._show_banner(
                f"{what} to Trash.",
                undo=lambda: schedule_coro(self._undo_trash(trashed_ids, folder_ids)),
            )

    async def _undo_trash(self, file_ids: list[str], folder_ids: list[str]) -> None:
        from tahmeed.services.receipt_storage_service import (
            restore_receipt_trash,
            restore_receipt_trash_folder,
        )

        self._hide_banner()
        restored = 0
        try:
            with UploadBusy(self, "Restoring from Trash…", title="Undo"):
                for start in range(0, len(file_ids), _TRASH_BATCH):
                    res = await restore_receipt_trash(file_ids[start : start + _TRASH_BATCH])
                    restored += int(res.get("restored") or 0)
                for fid in folder_ids:
                    res = await restore_receipt_trash_folder(fid)
                    restored += int(res.get("restored") or 0)
        except Exception as exc:
            QMessageBox.warning(self, "Undo", f"Could not restore everything:\n{exc}")
        await self.refresh()
        self._show_banner(f"Restored {restored} file(s) from Trash.")

    # ── Change filing month (fix a wrong "File as" date) ───────────────────

    def _ask_filing_date(
        self,
        count: int,
        lines: list[str],
        current: QDate,
        *,
        from_months: list[str] | None = None,
        suggested: QDate | None = None,
    ) -> QDate | None:
        """From → To month picker. Re-file stays disabled until the month differs."""
        import calendar as _cal

        from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QSpinBox

        months_now = sorted({m for m in (from_months or []) if m})
        dlg = QDialog(self)
        dlg.setWindowTitle("Change filing month")
        dlg.setStyleSheet(f"QDialog{{background:{_CARD};}} QLabel{{color:{_TEXT};}}")
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(10)
        head = QLabel(f"Re-file {count} file(s) under another month")
        head.setStyleSheet("font-size:14px; font-weight:600; font-family:'Segoe UI';")
        lay.addWidget(head)
        if lines:
            info = QLabel("\n".join(f"• {line}" for line in lines[:8]))
            info.setStyleSheet(f"color:{_MUTED}; font-size:12px; font-family:'Segoe UI';")
            info.setWordWrap(True)
            lay.addWidget(info)
        if months_now:
            shown = ", ".join(_month_folder_label(m) for m in months_now[:4])
            if len(months_now) > 4:
                shown += f" (+{len(months_now) - 4} more)"
            now_lbl = QLabel(f"Filed now under:  <b>{shown}</b>")
            lay.addWidget(now_lbl)
        start = suggested if suggested is not None and suggested.isValid() else current
        row = QHBoxLayout()
        row.addWidget(QLabel("Move them to:"))
        month_box = QComboBox()
        for m in range(1, 13):
            month_box.addItem(f"{m:02d} · {_cal.month_name[m]}", m)
        month_box.setCurrentIndex(start.month() - 1)
        year_box = QSpinBox()
        year_box.setRange(2000, 2100)
        year_box.setValue(start.year())
        row.addWidget(month_box, 1)
        row.addWidget(year_box)
        lay.addLayout(row)
        hint = QLabel()
        hint.setWordWrap(True)
        lay.addWidget(hint)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok = buttons.button(QDialogButtonBox.Ok)
        ok.setText("Re-file")

        def _target_key() -> str:
            return f"{year_box.value():04d}-{int(month_box.currentData()):02d}"

        def _sync() -> None:
            key = _target_key()
            same = months_now == [key]
            ok.setEnabled(not same)
            if same:
                hint.setText(
                    f"They are already filed under {_month_folder_label(key)} — "
                    "pick the month they belong to."
                )
                hint.setStyleSheet("color:#B45309; font-size:11px; font-family:'Segoe UI';")
            else:
                hint.setText(
                    f"They move to …/{key[:4]}/{key[5:]} ({_month_folder_label(key)}), "
                    "in the same folder."
                )
                hint.setStyleSheet(
                    f"color:{_MUTED}; font-size:11px; font-family:'Segoe UI';"
                )

        month_box.currentIndexChanged.connect(lambda *_: _sync())
        year_box.valueChanged.connect(lambda *_: _sync())
        _sync()
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        lay.addWidget(buttons)
        dlg.resize(440, dlg.sizeHint().height())
        if dlg.exec() != QDialog.Accepted or not ok.isEnabled():
            return None
        year, month = year_box.value(), int(month_box.currentData())
        day = min(max(1, current.day()), _cal.monthrange(year, month)[1])
        return QDate(year, month, day)

    async def _refile_selected(self) -> None:
        picked = self._selected_content_rows()
        rows = [r for r in picked if r.get("_row_kind") in ("file", "month", "year", "day")]
        folders = [
            dict(r.get("folder") or {})
            for r in picked
            if r.get("_row_kind") == "folder"
            and self._kind == "custom"
            and (r.get("folder") or {}).get("id")
        ]
        if not rows and not folders:
            QMessageBox.information(
                self,
                "Change filing month",
                "Highlight the files (or a month folder) that were filed under the "
                "wrong month, then choose Change filing month.",
            )
            return
        show_widget_loading(self._table, "Counting…")
        try:
            files, _folders, lines = await self._expand_rows(rows)
            extra, extra_lines = await self._files_in_folders(folders)
        except Exception as exc:
            QMessageBox.critical(self, "Change filing month", f"Could not list files:\n{exc}")
            return
        finally:
            hide_widget_loading(self._table)
        seen = {str(f.get("id")) for f in files}
        files += [f for f in extra if str(f.get("id")) not in seen]
        await self._refile_files(files, lines + extra_lines)

    async def _files_in_folders(
        self, folders: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[str]]:
        files: list[dict[str, Any]] = []
        lines: list[str] = []
        for f in folders:
            got = await list_all_record_files(
                kind="custom", folder_id=str(f.get("id")), include_subfolders=True
            )
            files.extend(got)
            lines.append(
                f"Folder “{f.get('label')}” and its subfolders — {len(got)} file(s)"
            )
        return files, lines

    async def _refile_folders(self, folders: list[dict[str, Any]]) -> None:
        folders = [f for f in folders if f.get("id")]
        if not folders or self._kind != "custom":
            return
        show_widget_loading(self._table, "Counting…")
        try:
            files, lines = await self._files_in_folders(folders)
        except Exception as exc:
            QMessageBox.critical(self, "Change filing month", f"Could not list files:\n{exc}")
            return
        finally:
            hide_widget_loading(self._table)
        await self._refile_files(files, lines)

    async def _refile_files(self, files: list[dict[str, Any]], lines: list[str]) -> None:
        if not files:
            QMessageBox.information(
                self, "Change filing month", "There are no files there to re-file."
            )
            return
        first = str((files[0].get("record") or {}).get("file_date") or "")
        current = QDate.fromString(first[:10], "yyyy-MM-dd")
        if not current.isValid():
            current = self._file_as.date()
        from_months = sorted({_file_month_key(f) or "unknown" for f in files})
        file_as = self._file_as.date()
        suggested = (
            file_as
            if file_as.isValid() and file_as.toString("yyyy-MM") not in from_months
            else current
        )
        new_date = self._ask_filing_date(
            len(files), lines, current, from_months=from_months, suggested=suggested
        )
        if new_date is None:
            return
        iso = new_date.toString("yyyy-MM-dd")
        moved = await self._run_refile(files, iso)
        if not moved:
            return
        originals = [
            (f, str((f.get("record") or {}).get("file_date") or "")[:10]
             or str(f.get("uploaded_at") or "")[:10])
            for f in moved
        ]
        self._show_banner(
            f"Re-filed {len(moved)} file(s) under "
            f"{_month_folder_label(iso[:7])}.",
            undo=lambda: schedule_coro(self._undo_refile(originals)),
        )

    async def _run_refile(
        self, files: list[dict[str, Any]], iso: str, *, verb: str = "Re-filing"
    ) -> list[dict[str, Any]]:
        from tahmeed.services.chunked_transfer import TransferProgress

        groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for f in files:
            rec = f.get("record") or {}
            key = (
                str(rec.get("kind") or self._kind),
                str(rec.get("folder_id") or ""),
                str(rec.get("ref_key") or ""),
            )
            groups.setdefault(key, []).append(f)
        moved: list[dict[str, Any]] = []
        skipped = 0
        error: Exception | None = None
        where = f"{self._current_folder_name()} › {iso[:4]} › {iso[5:7]}"
        with UploadBusy(self, f"{verb}…", title="Change filing month") as busy:
            progress = TransferProgress(
                bytes_total=sum(int(f.get("size") or 0) for f in files),
                files_total=len(files),
                on_progress=busy.transfer_callback(verb=verb, destination=where),
            )
            progress.emit(force=True)
            try:
                for (kind, folder_id, ref_key), group in groups.items():
                    for start in range(0, len(group), _TRASH_BATCH):
                        batch = group[start : start + _TRASH_BATCH]
                        res = await move_record_files(
                            [str(f.get("id")) for f in batch],
                            kind=kind,
                            ref_key="" if folder_id else ref_key,
                            folder_id=folder_id,
                            file_date=iso,
                        )
                        if str((res or {}).get("file_date") or "")[:10] != iso:
                            # Older API: it ignores the new month and leaves the
                            # files where they were — never report that as done.
                            raise RuntimeError(
                                "The server did not apply the new month — the "
                                "Tahmeed API needs updating before files can be "
                                "re-filed. Nothing was changed."
                            )
                        n_ok = int((res or {}).get("moved") or 0)
                        skipped += len(batch) - n_ok
                        moved.extend(batch[:n_ok])
                        progress.add_bytes(
                            sum(int(f.get("size") or 0) for f in batch),
                            current=str(batch[-1].get("original_filename") or ""),
                        )
                        for f in batch:
                            progress.file_finished(str(f.get("original_filename") or ""))
                progress.set_phase("done")
            except Exception as exc:
                error = exc
        await self.refresh()
        if error is not None:
            QMessageBox.warning(
                self,
                "Change filing month",
                f"Re-filed {len(moved)} of {len(files)} file(s), then stopped:\n{error}",
            )
        elif skipped:
            QMessageBox.warning(
                self,
                "Change filing month",
                f"Re-filed {len(moved)} of {len(files)} file(s). The server skipped "
                f"{skipped} (in Trash, or its stored copy could not be found).",
            )
        return moved

    async def _undo_refile(self, originals: list[tuple[dict[str, Any], str]]) -> None:
        self._hide_banner()
        by_date: dict[str, list[dict[str, Any]]] = {}
        for f, day in originals:
            if day:
                by_date.setdefault(day, []).append(f)
        n = 0
        for day, group in by_date.items():
            n += len(await self._run_refile(group, day, verb="Undoing"))
        self._show_banner(f"Put {n} file(s) back under their original month.")

    # ── Move to… (relocate folders / files, like Explorer's "Move to") ────

    def _custom_descendants(self, folder_ids: set[str]) -> set[str]:
        """*folder_ids* plus every custom folder beneath them."""
        children: dict[str, list[str]] = {}
        for row in self._destinations.get("custom") or []:
            pid = str(row.get("parent_id") or "")
            children.setdefault(pid, []).append(str(row.get("id") or ""))
        out: set[str] = set()
        stack = [f for f in folder_ids if f]
        while stack:
            fid = stack.pop()
            if fid in out:
                continue
            out.add(fid)
            stack.extend(children.get(fid, []))
        return out

    def _custom_path_label(self, folder_id: str) -> str:
        by_id = {
            str(r.get("id") or ""): r for r in self._destinations.get("custom") or []
        }
        parts: list[str] = []
        cur = by_id.get(folder_id)
        guard = 0
        while cur is not None and guard < 16:
            guard += 1
            parts.append(str(cur.get("label") or cur.get("ref_key") or "Untitled"))
            cur = by_id.get(str(cur.get("parent_id") or ""))
        return " › ".join(["Custom", *reversed(parts)])

    def _ask_move_target(
        self,
        *,
        heading: str,
        lines: list[str],
        exclude: set[str],
        allow_top: bool,
        current_parent: str | None = None,
    ) -> str | None:
        """Folder picker. Returns the target custom folder id ('' = top level)."""
        from PySide6.QtWidgets import QDialog, QDialogButtonBox

        dlg = QDialog(self)
        dlg.setWindowTitle("Move to")
        dlg.setStyleSheet(f"QDialog{{background:{_CARD};}} QLabel{{color:{_TEXT};}}")
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(8)
        head = QLabel(heading)
        head.setStyleSheet("font-size:14px; font-weight:600; font-family:'Segoe UI';")
        head.setWordWrap(True)
        lay.addWidget(head)
        if lines:
            info = QLabel("\n".join(f"• {line}" for line in lines[:8]))
            info.setStyleSheet(f"color:{_MUTED}; font-size:12px; font-family:'Segoe UI';")
            info.setWordWrap(True)
            lay.addWidget(info)
        lay.addWidget(QLabel("Choose the destination folder:"))
        tree = QTreeWidget()
        tree.setHeaderHidden(True)
        tree.setMinimumHeight(280)
        folder_icon = qta.icon("mdi.folder", color="#E8B84A")
        top = QTreeWidgetItem(["Custom (top level)"])
        top.setIcon(0, qta.icon("mdi.folder-star-outline", color=_TEXT))
        top.setData(0, Qt.UserRole, "")
        if not allow_top:
            top.setFlags(top.flags() & ~Qt.ItemIsSelectable)
        tree.addTopLevelItem(top)
        rows = list(self._destinations.get("custom") or [])
        known = {str(r.get("id") or "") for r in rows}
        nodes: dict[str, QTreeWidgetItem] = {}
        pending = [r for r in rows if r.get("id")]
        for _ in range(len(pending) + 2):
            if not pending:
                break
            nxt = []
            for row in pending:
                fid = str(row["id"])
                pid = str(row.get("parent_id") or "")
                if pid and pid in known and pid not in nodes:
                    nxt.append(row)
                    continue
                node = QTreeWidgetItem(
                    [str(row.get("label") or row.get("ref_key") or "Untitled")]
                )
                node.setIcon(0, folder_icon)
                node.setData(0, Qt.UserRole, fid)
                if fid in exclude:
                    node.setDisabled(True)
                    node.setToolTip(0, "Can't move a folder into itself.")
                (nodes.get(pid) or top).addChild(node)
                nodes[fid] = node
            if len(nxt) == len(pending):
                break
            pending = nxt
        tree.expandItem(top)
        lay.addWidget(tree, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok = buttons.button(QDialogButtonBox.Ok)
        ok.setText("Move here")
        ok.setEnabled(False)

        def _sync() -> None:
            item = tree.currentItem()
            target = None if item is None else str(item.data(0, Qt.UserRole) or "")
            valid = (
                item is not None
                and not item.isDisabled()
                and (bool(target) or allow_top)
                and (current_parent is None or target != current_parent)
            )
            ok.setEnabled(bool(valid))

        tree.currentItemChanged.connect(lambda *_: _sync())
        tree.itemDoubleClicked.connect(
            lambda *_: dlg.accept() if ok.isEnabled() else None
        )
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        lay.addWidget(buttons)
        dlg.resize(440, 520)
        if dlg.exec() != QDialog.Accepted or not ok.isEnabled():
            return None
        item = tree.currentItem()
        return None if item is None else str(item.data(0, Qt.UserRole) or "")

    async def _move_selected(self, rows: list[dict[str, Any]] | None = None) -> None:
        """Move highlighted folders / files / months to another custom folder."""
        rows = list(rows if rows is not None else self._selected_content_rows())
        folder_rows = [r for r in rows if r.get("_row_kind") == "folder"]
        folders = [
            dict(r.get("folder") or {})
            for r in folder_rows
            if (r.get("folder") or {}).get("id") and self._kind == "custom"
        ]
        file_like = [r for r in rows if r.get("_row_kind") in ("file", "month", "year", "day")]
        if not folders and not file_like:
            QMessageBox.information(
                self,
                "Move to",
                "Highlight the folders or files you want to move first.",
            )
            return
        files: list[dict[str, Any]] = []
        lines: list[str] = []
        if file_like:
            show_widget_loading(self._table, "Counting…")
            try:
                files, _f, lines = await self._expand_rows(file_like)
            finally:
                hide_widget_loading(self._table)
        for f in folders:
            lines.append(
                f"Folder “{f.get('label')}” and everything in it — "
                f"{int(f.get('file_count') or 0)} file(s)"
            )
        await self._move_to(folders=folders, files=files, lines=lines)

    async def _move_tree_folder(self) -> None:
        """Navigation tree → Move to… for the folder you are in."""
        sel = dict(self._selected or {})
        if self._kind != "custom" or not sel.get("id"):
            return
        await self._move_to(
            folders=[sel],
            files=[],
            lines=[f"Folder “{sel.get('label')}” and everything in it"],
        )

    async def _move_to(
        self,
        *,
        folders: list[dict[str, Any]],
        files: list[dict[str, Any]],
        lines: list[str],
    ) -> None:
        moving_ids = {str(f.get("id")) for f in folders}
        exclude = self._custom_descendants(moving_ids)
        only_folder_parent = (
            str(folders[0].get("parent_id") or "")
            if len(folders) == 1 and not files
            else None
        )
        n = len(folders) + len(files)
        target = self._ask_move_target(
            heading=f"Move {n} item(s) to another folder",
            lines=lines,
            exclude=exclude,
            # Files must live in a folder; folders may go to the top level.
            allow_top=not files,
            current_parent=only_folder_parent,
        )
        if target is None:
            return
        where = self._custom_path_label(target) if target else "Custom"
        undo_folders: list[tuple[str, str]] = []
        moved_files: list[dict[str, Any]] = []
        errors: list[str] = []
        total_bytes = sum(int(f.get("size") or 0) for f in files) + sum(
            int(f.get("total_size") or 0) for f in folders
        )
        total_files = len(files) + sum(int(f.get("file_count") or 0) for f in folders)
        from tahmeed.services.chunked_transfer import TransferProgress

        with UploadBusy(self, "Moving…", title="Move to") as busy:
            progress = TransferProgress(
                bytes_total=total_bytes,
                files_total=max(1, total_files),
                on_progress=busy.transfer_callback(verb="Moving", destination=where),
            )
            progress.emit(force=True)
            for f in folders:
                label = str(f.get("label") or "")
                progress.set_phase("uploading", current=f"Folder {label}")
                try:
                    await move_custom_folder(str(f.get("id")), target)
                    undo_folders.append((str(f.get("id")), str(f.get("parent_id") or "")))
                except Exception as exc:
                    errors.append(f"{label}: {exc}")
                    continue
                progress.add_bytes(int(f.get("total_size") or 0), current=label)
                for _ in range(int(f.get("file_count") or 0)):
                    progress.file_finished(label)
            for start in range(0, len(files), _TRASH_BATCH):
                batch = files[start : start + _TRASH_BATCH]
                try:
                    res = await move_record_files(
                        [str(f.get("id")) for f in batch],
                        kind="custom",
                        folder_id=target,
                    )
                except Exception as exc:
                    errors.append(str(exc))
                    break
                n_ok = int((res or {}).get("moved") or 0)
                if n_ok < len(batch):
                    errors.append(
                        f"The server skipped {len(batch) - n_ok} file(s) (in Trash, "
                        "or its stored copy could not be found)."
                    )
                moved_files.extend(batch[:n_ok])
                progress.add_bytes(
                    sum(int(f.get("size") or 0) for f in batch),
                    current=str(batch[-1].get("original_filename") or ""),
                )
                for f in batch:
                    progress.file_finished(str(f.get("original_filename") or ""))
            progress.set_phase("done")
        await self.refresh()
        if errors:
            QMessageBox.warning(
                self, "Move to", "Some items could not be moved:\n" + "\n".join(errors[:6])
            )
        done = len(undo_folders) + len(moved_files)
        if not done:
            return
        parts = []
        if undo_folders:
            parts.append(f"{len(undo_folders)} folder(s)")
        if moved_files:
            parts.append(f"{len(moved_files)} file(s)")
        self._show_banner(
            f"Moved {' and '.join(parts)} → {where}.",
            undo=lambda: schedule_coro(self._undo_move(undo_folders, moved_files)),
        )

    async def _undo_move(
        self, folders: list[tuple[str, str]], files: list[dict[str, Any]]
    ) -> None:
        self._hide_banner()
        errors: list[str] = []
        with UploadBusy(self, "Undoing move…", title="Move to"):
            for fid, parent in folders:
                try:
                    await move_custom_folder(fid, parent)
                except Exception as exc:
                    errors.append(str(exc))
            groups: dict[tuple[str, str, str], list[str]] = {}
            for f in files:
                rec = f.get("record") or {}
                key = (
                    str(rec.get("kind") or "custom"),
                    str(rec.get("folder_id") or ""),
                    str(rec.get("ref_key") or ""),
                )
                groups.setdefault(key, []).append(str(f.get("id")))
            for (kind, folder_id, ref_key), ids in groups.items():
                try:
                    await move_record_files(
                        ids,
                        kind=kind,
                        ref_key="" if folder_id else ref_key,
                        folder_id=folder_id,
                    )
                except Exception as exc:
                    errors.append(str(exc))
        await self.refresh()
        if errors:
            QMessageBox.warning(self, "Undo move", "\n".join(errors[:6]))
        else:
            self._show_banner("Move undone — everything is back where it was.")

    # ── Feedback banner (Undo) ────────────────────────────────────────────

    def _show_banner(self, text: str, *, undo=None, tone: str = "ok") -> None:
        self._status.setText(text)
        if hasattr(self, "_banner"):
            self._banner.show_message(text, action=undo, tone=tone)

    def _hide_banner(self) -> None:
        if hasattr(self, "_banner"):
            self._banner.dismiss()

    def _on_banner_undo(self) -> None:
        if hasattr(self, "_banner"):
            self._banner._on_action()

    # ── Data load ─────────────────────────────────────────────────────────

    async def refresh(self) -> None:
        if self._loading:
            return
        self._loading = True
        show_widget_loading(self, "Loading Records…")
        try:
            payload = await list_destinations()
            self._destinations = {
                "custom": list(payload.get("custom") or []),
                "item": list(payload.get("items") or []),
                "supplier": list(payload.get("suppliers") or []),
                "separate": list(payload.get("separate") or []),
            }
            self._groupings = dict(payload.get("groupings") or {})
            # Preserve selection by id/ref_key when possible
            prev = dict(self._selected) if self._selected else None
            # Stay in the open year / month (Explorer keeps your place after a
            # delete, upload or refresh) instead of jumping back to the folder.
            loc = (self._year_key, self._month_key, self._day_key)
            self._populate_dest_tree()
            if prev:
                self._pending_history_loc = loc
                try:
                    self._reselect(prev)
                finally:
                    self._pending_history_loc = None
                if self._selected:
                    self._year_key, self._month_key, self._day_key = loc
            await self._load_files(show_overlay=False)
            self._status.setText(
                f"Custom {len(self._destinations['custom'])} · "
                f"Items {len(self._destinations['item'])} · "
                f"Suppliers {len(self._destinations['supplier'])} · "
                f"Separate {len(self._destinations['separate'])}"
            )
        except Exception as exc:
            self._status.setText(f"Could not load destinations: {exc}")
            QMessageBox.warning(self, "Records", f"Could not load destinations:\n{exc}")
        finally:
            hide_widget_loading(self)
            self._loading = False

    def _iter_tree_items(self, root: QTreeWidgetItem | None = None):
        if root is None:
            for i in range(self._dest_tree.topLevelItemCount()):
                item = self._dest_tree.topLevelItem(i)
                yield item
                yield from self._iter_tree_items(item)
            return
        for i in range(root.childCount()):
            child = root.child(i)
            yield child
            yield from self._iter_tree_items(child)

    def _reselect(self, prev: dict[str, Any]) -> None:
        target_id = str(prev.get("id") or "")
        target_key = str(prev.get("ref_key") or "")
        for item in self._iter_tree_items():
            data = item.data(0, Qt.UserRole) or {}
            if data.get("_all"):
                continue
            hit = False
            if target_id and str(data.get("id") or "") == target_id:
                hit = True
            elif target_key and str(data.get("ref_key") or "") == target_key:
                hit = True
            if not hit:
                continue
            # Expand ancestors so the node is visible
            parent = item.parent()
            while parent is not None:
                parent.setExpanded(True)
                parent = parent.parent()
            self._dest_tree.setCurrentItem(item)
            self._dest_tree.scrollToItem(item)
            return

    def _scope_filters(self) -> dict[str, Any]:
        """kind + folder_id / ref_key for the current destination."""
        kwargs: dict[str, Any] = {"kind": self._kind}
        if self._selected:
            if self._kind == "custom" and self._selected.get("id"):
                kwargs["folder_id"] = str(self._selected["id"])
            else:
                kwargs["ref_key"] = str(self._selected.get("ref_key") or "")
        return kwargs

    def _location_bounds(self) -> tuple[str, str] | None:
        """Date bounds of the open day / month / year, else None."""
        if self._day_key:
            return self._day_key, self._day_key
        if self._month_key and self._month_key != "unknown":
            return _month_date_bounds(self._month_key)
        if self._year_key and self._year_key != "unknown":
            return _year_date_bounds(self._year_key)
        return None

    async def _load_files(self, *, show_overlay: bool = True) -> None:
        self._load_seq += 1
        seq = self._load_seq
        if show_overlay:
            show_widget_loading(self._table, "Loading…")
        try:
            q = self._search.text().strip()
            in_period = bool(self._year_key or self._month_key)
            # Subfolders only show at the folder level (not inside YYYY / MM).
            folders = [] if in_period else self._child_folders()
            if q:
                needle = q.lower()
                folders = [
                    f
                    for f in folders
                    if needle
                    in str(
                        f.get("display_label") or f.get("label") or f.get("ref_key") or ""
                    ).lower()
                ]

            year_rows: list[dict[str, Any]] = []
            month_rows: list[dict[str, Any]] = []
            day_rows: list[dict[str, Any]] = []
            files: list[dict[str, Any]] = []
            scope = self._scope_filters()

            if q:
                # Explorer search: this folder + every subfolder, limited to the
                # open year / month. At a kind root it searches the whole kind.
                filters: dict[str, Any] = {**scope, "q": q}
                if scope.get("folder_id"):
                    filters["include_subfolders"] = True
                bounds = self._location_bounds()
                if bounds:
                    filters["date_from"], filters["date_to"] = bounds
                files = await list_all_record_files(max_rows=5_000, **filters)
                if self._month_key == "unknown" or self._year_key == "unknown":
                    files = [r for r in files if not _file_month_key(r)]
            elif self._selected is None:
                # Kind roots list destination folders only (no duplicate files).
                files = []
            elif self._month_key == "unknown" or (
                self._year_key == "unknown" and self._month_key
            ):
                # "Unknown month": legacy rows with no usable date.
                files = [
                    r
                    for r in await list_all_record_files(**scope)
                    if not _file_month_key(r)
                ]
            else:
                # Each file sits at the level of the grouping it was filed with:
                #   folder → flat files + YYYY folders
                #   YYYY   → year files + MM folders
                #   MM     → month files + DD folders
                #   DD     → day files
                periods = await list_record_periods(**scope)
                here_mode = ""  # grouping of the files that sit at this level
                if self._day_key:
                    here_mode = "day"
                elif self._month_key:
                    here_mode = "month"
                    days: dict[str, dict[str, int]] = {}
                    for p in periods:
                        key = str(p.get("period_key") or "")
                        if p.get("grouping") != "day" or key[:7] != self._month_key:
                            continue
                        agg = days.setdefault(key, {"file_count": 0, "total_size": 0})
                        agg["file_count"] += int(p.get("file_count") or 0)
                        agg["total_size"] += int(p.get("total_size") or 0)
                    for key in sorted(days):
                        day_rows.append(
                            {
                                "_row_kind": "day",
                                "day_key": key,
                                "label": _day_label(key),
                                **days[key],
                            }
                        )
                elif self._year_key:
                    here_mode = "year"
                    months: dict[str, dict[str, int]] = {}
                    for p in periods:
                        key = str(p.get("period_key") or "")
                        if p.get("grouping") not in ("month", "day"):
                            continue
                        if key == "unknown":
                            mk = "unknown"
                            if self._year_key != "unknown":
                                continue
                        else:
                            if key[:4] != self._year_key:
                                continue
                            mk = key[:7]
                        agg = months.setdefault(mk, {"file_count": 0, "total_size": 0})
                        agg["file_count"] += int(p.get("file_count") or 0)
                        agg["total_size"] += int(p.get("total_size") or 0)
                    for key in sorted(months):
                        month_rows.append(
                            {
                                "_row_kind": "month",
                                "month_key": key,
                                "label": _month_short_label(key),
                                **months[key],
                            }
                        )
                else:
                    here_mode = "flat"
                    years: dict[str, dict[str, Any]] = {}
                    for p in periods:
                        mode = str(p.get("grouping") or "")
                        if mode == "flat":
                            continue
                        key = str(p.get("period_key") or "")
                        y = "unknown" if key == "unknown" else key[:4]
                        agg = years.setdefault(
                            y, {"months": set(), "file_count": 0, "total_size": 0}
                        )
                        if mode in ("month", "day"):
                            agg["months"].add(key[:7])
                        agg["file_count"] += int(p.get("file_count") or 0)
                        agg["total_size"] += int(p.get("total_size") or 0)
                    for y in sorted(years):
                        agg = years[y]
                        year_rows.append(
                            {
                                "_row_kind": "year",
                                "year_key": y,
                                "label": _year_label(y),
                                "months": len(agg["months"]),
                                "file_count": agg["file_count"],
                                "total_size": agg["total_size"],
                            }
                        )
                # Fetch the loose files of this level only when there are any.
                bounds = self._location_bounds()
                has_here = any(
                    p.get("grouping") == here_mode
                    and (
                        here_mode == "flat"
                        or (
                            bounds is not None
                            and _period_in_bounds(str(p.get("period_key") or ""), bounds)
                        )
                    )
                    for p in periods
                )
                if has_here:
                    filters_here: dict[str, Any] = {**scope, "grouping": here_mode}
                    if bounds and here_mode != "flat":
                        filters_here["date_from"], filters_here["date_to"] = bounds
                    files = await list_all_record_files(**filters_here)

            if seq != self._load_seq:
                return  # a newer navigation already replaced this view
            self._files = files
            self._content_rows = (
                [{"_row_kind": "folder", "folder": f} for f in folders]
                + year_rows
                + month_rows
                + day_rows
                + [{"_row_kind": "file", "file": f} for f in files]
            )
            self._fill_table()
            dest = (
                (self._selected or {}).get("display_label")
                or (self._selected or {}).get("label")
                or (self._selected or {}).get("ref_key")
                or f"All {self._kind}"
            )
            if self._year_key:
                dest = f"{dest} / {_year_label(self._year_key)}"
            if self._month_key:
                dest = f"{dest} / {_month_short_label(self._month_key)}"
            if self._day_key:
                dest = f"{dest} / {_day_label(self._day_key)}"
            parts = [f"{len(folders)} folder(s)"]
            if year_rows:
                parts.append(f"{len(year_rows)} year(s)")
            if month_rows:
                parts.append(f"{len(month_rows)} month(s)")
            if day_rows:
                parts.append(f"{len(day_rows)} day(s)")
            total_files = len(files) + sum(
                int(r.get("file_count") or 0) for r in year_rows + month_rows + day_rows
            )
            parts.append(f"{total_files} file(s)")
            text = " · ".join(parts) + f" · {dest}"
            if q:
                text = f"Search “{q}” in {self._location_name()} (incl. subfolders) · " + text
            self._status.setText(text)
            self._sync_records_address(push_history=False)
            self._sync_up_enabled()
        except Exception as exc:
            if seq != self._load_seq:
                return
            self._files = []
            self._content_rows = []
            self._fill_table()
            self._status.setText(f"Could not load files: {exc}")
        finally:
            if show_overlay:
                hide_widget_loading(self._table)

    def _fill_table(self) -> None:
        self._table.setRowCount(0)
        cut_ids = self._cut_file_ids()
        searching = bool(self._search.text().strip())
        for idx, entry in enumerate(self._content_rows):
            r = self._table.rowCount()
            self._table.insertRow(r)
            bg = _stripe(r)
            is_cut = False
            if entry.get("_row_kind") == "folder":
                folder = entry.get("folder") or {}
                name = str(
                    folder.get("label")
                    or folder.get("ref_key")
                    or "Untitled"
                )
                path = str(
                    folder.get("display_label") or folder.get("label") or name
                )
                total_size = int(folder.get("total_size") or 0)
                file_count = int(folder.get("file_count") or 0)
                size_s = _fmt_size(total_size) if total_size > 0 else (
                    "0 B" if file_count == 0 else "—"
                )
                if total_size <= 0 and file_count > 0:
                    # Count known but sizes missing on older payloads
                    size_s = f"{file_count} file(s)"
                values = [name, "Folder", "—", "—", path, "—", size_s]
                tip = f"Open folder: {path}"
                if file_count or total_size:
                    tip = (
                        f"{file_count} file(s) · {_fmt_size(total_size)}\n{tip}"
                    )
                payload = {"_row_kind": "folder", "folder": folder}
                icon = qta.icon("mdi.folder-outline", color=_ACCENT)
            elif entry.get("_row_kind") == "year":
                year_key = str(entry.get("year_key") or "")
                name = str(entry.get("label") or _year_label(year_key))
                total_size = int(entry.get("total_size") or 0)
                file_count = int(entry.get("file_count") or 0)
                n_months = int(entry.get("months") or 0)
                values = [
                    name,
                    "Year",
                    "—",
                    year_key if year_key != "unknown" else "—",
                    f"{year_key}/" if year_key != "unknown" else "—",
                    f"{n_months} month(s) · {file_count} file(s)",
                    _fmt_size(total_size),
                ]
                tip = (
                    f"Open year {name}\n"
                    f"{n_months} month(s) · {file_count} file(s) · {_fmt_size(total_size)}"
                )
                payload = {
                    "_row_kind": "year",
                    "year_key": year_key,
                    "label": name,
                }
                icon = qta.icon("mdi.folder-outline", color=_FOLDER)
            elif entry.get("_row_kind") == "month":
                month_key = str(entry.get("month_key") or "")
                name = str(entry.get("label") or _month_short_label(month_key))
                total_size = int(entry.get("total_size") or 0)
                file_count = int(entry.get("file_count") or 0)
                size_s = _fmt_size(total_size) if total_size > 0 else (
                    "0 B" if file_count == 0 else "—"
                )
                ym_path = month_key.replace("-", "/") if month_key else "—"
                long_name = (
                    _month_folder_label(month_key)
                    if month_key != "unknown"
                    else "Unknown month"
                )
                values = [
                    name,
                    "Month",
                    "—",
                    month_key or "—",
                    ym_path,
                    f"{long_name} · {file_count} file(s)",
                    size_s,
                ]
                tip = (
                    f"Open filing month {long_name}\n"
                    f"{file_count} file(s) · {_fmt_size(total_size)}\n"
                    f"Server path …/{ym_path}/"
                )
                payload = {
                    "_row_kind": "month",
                    "month_key": month_key,
                    "label": name,
                }
                icon = qta.icon("mdi.folder-clock-outline", color=_ACCENT)
            elif entry.get("_row_kind") == "day":
                day_key = str(entry.get("day_key") or "")
                name = str(entry.get("label") or _day_label(day_key))
                total_size = int(entry.get("total_size") or 0)
                file_count = int(entry.get("file_count") or 0)
                ymd_path = day_key.replace("-", "/") if day_key else "—"
                values = [
                    name,
                    "Day",
                    "—",
                    day_key or "—",
                    ymd_path,
                    f"{day_key} · {file_count} file(s)",
                    _fmt_size(total_size) if total_size > 0 else "—",
                ]
                tip = (
                    f"Open day {day_key}\n"
                    f"{file_count} file(s) · {_fmt_size(total_size)}\n"
                    f"Server path …/{ymd_path}/"
                )
                payload = {"_row_kind": "day", "day_key": day_key, "label": name}
                icon = qta.icon("mdi.folder-clock-outline", color="#0F766E")
            else:
                row = entry.get("file") or {}
                rec = row.get("record") or {}
                kind = str(rec.get("kind") or "").strip().lower()
                kind_title = {
                    "item": "Item",
                    "supplier": "Supplier",
                    "separate": "Separate",
                    "custom": "Custom",
                }.get(kind, kind.title() if kind else "Records")
                # Type = item / folder name (what the paper belongs under)
                type_s = str(rec.get("label") or rec.get("ref_key") or kind_title)
                if rec.get("from_approved"):
                    status_s = "Approved · bridged"
                else:
                    # Company paper — not chase approval
                    status_s = "Records"
                note = str(rec.get("note") or "—")
                if rec.get("from_approved") and note == "—":
                    note = "Chase approved"
                filed = str(rec.get("file_date") or "").strip()
                filed_display = filed if filed else _fmt_when(row.get("uploaded_at"))
                name = str(row.get("original_filename") or "—")
                dest_s = kind_title
                if searching:
                    # Hits come from subfolders / other months: show where.
                    mk = _file_month_key(row)
                    dest_s = mk.replace("-", "/") if mk else kind_title
                values = [
                    name,
                    type_s,
                    status_s,
                    filed_display,
                    dest_s,
                    note,
                    _fmt_size(int(row.get("size") or 0)),
                ]
                tip = f"Uploaded: {_fmt_when(row.get('uploaded_at'))}"
                if filed:
                    tip = f"Filed as: {filed}\n{tip}"
                fid = str(row.get("id") or "")
                payload = {"_row_kind": "file", "id": fid}
                is_cut = bool(fid and fid in cut_ids)
                icon = qta.icon(
                    "mdi.file-outline",
                    color=_CUT_FADE if is_cut else _MUTED,
                )
                if is_cut:
                    tip = f"Cut — paste into another folder\n{tip}"

            for c, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setBackground(bg)
                if c == 0:
                    item.setData(Qt.UserRole, payload)
                    item.setIcon(icon)
                    item.setToolTip(tip)
                if c == 3 and entry.get("_row_kind") == "file":
                    item.setToolTip(tip)
                if is_cut:
                    item.setForeground(QColor(_CUT_FADE))
                self._table.setItem(r, c, item)
            self._table.setRowHeight(r, _ROW_H)

    def _prefetch_highlighted(self) -> None:
        """One highlighted file → download it to this PC's archive (no folders)."""
        rows = self._selected_content_rows()
        if len(rows) != 1 or rows[0].get("_row_kind") != "file":
            return
        fid = str(rows[0].get("id") or "")
        row = next((f for f in self._files if str(f.get("id")) == fid), None)
        if row:
            prefetch_file(fid, **row_hints(row))

    def _selected_content(self) -> dict[str, Any] | None:
        items = self._table.selectedItems()
        if not items:
            return None
        cell = self._table.item(items[0].row(), 0)
        data = cell.data(Qt.UserRole) if cell else None
        return data if isinstance(data, dict) else None

    def _selected_file_id(self) -> str:
        data = self._selected_content()
        if not data or data.get("_row_kind") != "file":
            return ""
        return str(data.get("id") or "")

    def _on_content_double_clicked(self, row: int, _col: int) -> None:
        cell = self._table.item(row, 0)
        data = cell.data(Qt.UserRole) if cell else None
        if not isinstance(data, dict):
            return
        if data.get("_row_kind") == "folder":
            folder = data.get("folder") or {}
            self._open_folder(folder)
            return
        if data.get("_row_kind") == "year":
            self._open_year(str(data.get("year_key") or ""))
            return
        if data.get("_row_kind") == "month":
            self._open_month(str(data.get("month_key") or ""))
            return
        if data.get("_row_kind") == "day":
            self._open_day(str(data.get("day_key") or ""))
            return
        self._view_selected()

    def _open_year(self, year_key: str) -> None:
        key = (year_key or "").strip()
        if not key:
            return
        self._clear_search_silently()
        self._year_key = key
        self._month_key = self._day_key = None
        self._sync_records_address(push_history=True)
        schedule_coro(self._load_files())

    def _open_month(self, month_key: str) -> None:
        key = (month_key or "").strip()
        if not key:
            return
        self._clear_search_silently()
        self._year_key = "unknown" if key == "unknown" else key[:4]
        self._month_key = key
        self._day_key = None
        self._sync_records_address(push_history=True)
        schedule_coro(self._load_files())

    def _open_day(self, day_key: str) -> None:
        key = (day_key or "").strip()
        if len(key) < 10:
            return
        self._clear_search_silently()
        self._year_key, self._month_key, self._day_key = key[:4], key[:7], key
        self._sync_records_address(push_history=True)
        schedule_coro(self._load_files())

    def _open_folder(self, folder: dict[str, Any]) -> None:
        """Drill into a folder — sync left tree + reload contents."""
        if not folder:
            return
        self._year_key = self._month_key = self._day_key = None
        self._reselect(
            {
                "id": folder.get("id"),
                "ref_key": folder.get("ref_key"),
            }
        )
        # _reselect sets current tree item → _on_dest_changed loads files

    def _go_up(self) -> None:
        # Explorer order: DD → MM → YYYY → folder → parent folder → kind root
        if self._day_key or self._month_key or self._year_key:
            self._clear_search_silently()
            if self._day_key:
                self._day_key = None
            elif self._month_key:
                self._month_key = None
            else:
                self._year_key = None
            self._sync_records_address(push_history=True)
            schedule_coro(self._load_files())
            return
        if not self._selected:
            return
        if self._kind == "custom":
            parent_id = str(self._selected.get("parent_id") or "")
            if parent_id:
                parent = next(
                    (
                        r
                        for r in (self._destinations.get("custom") or [])
                        if str(r.get("id") or "") == parent_id
                    ),
                    None,
                )
                if parent:
                    self._reselect(
                        {"id": parent.get("id"), "ref_key": parent.get("ref_key")}
                    )
                    return
        # Back to kind root (Custom / Items / …)
        root = self._kind_roots.get(self._kind)
        if root is not None:
            self._dest_tree.setCurrentItem(root)

    def _view_selected(self) -> None:
        data = self._selected_content()
        if data and data.get("_row_kind") == "folder":
            self._open_folder(data.get("folder") or {})
            return
        if data and data.get("_row_kind") == "year":
            self._open_year(str(data.get("year_key") or ""))
            return
        if data and data.get("_row_kind") == "month":
            self._open_month(str(data.get("month_key") or ""))
            return
        if data and data.get("_row_kind") == "day":
            self._open_day(str(data.get("day_key") or ""))
            return
        fid = self._selected_file_id()
        if not fid:
            QMessageBox.information(
                self, "Records", "Select a file to view, or double-click a folder."
            )
            return
        row = next((f for f in self._files if str(f.get("id")) == fid), None)
        title = str((row or {}).get("original_filename") or "")
        open_receipt_viewer(self, fid, title_hint=title, row=row)

    # ── Custom folder CRUD ────────────────────────────────────────────────

    async def _new_custom(self) -> None:
        label, ok = QInputDialog.getText(
            self,
            "New custom folder",
            "Folder name (or Parent/Child for a nested path):",
        )
        if not ok:
            return
        label = " ".join((label or "").split())
        if not label:
            return
        try:
            folder = await create_custom_folder(label)
        except ApiError as exc:
            QMessageBox.warning(self, "Records", str(exc))
            return
        except Exception as exc:
            QMessageBox.critical(self, "Records", f"Could not create folder:\n{exc}")
            return
        await self.refresh()
        self._kind = "custom"
        self._on_kind("custom")
        self._reselect({"id": folder.get("id"), "ref_key": folder.get("ref_key")})
        shown = folder.get("display_label") or folder.get("label")
        self._status.setText(f"Created custom folder “{shown}”")

    async def _new_custom_subfolder(self) -> None:
        if not self._selected or not self._selected.get("id"):
            QMessageBox.information(
                self, "Records", "Select a parent custom folder first."
            )
            return
        parent_name = str(
            self._selected.get("display_label")
            or self._selected.get("label")
            or "folder"
        )
        label, ok = QInputDialog.getText(
            self,
            "New subfolder",
            f"Subfolder name under “{parent_name}”:",
        )
        if not ok:
            return
        label = " ".join((label or "").split())
        if not label:
            return
        if "/" in label or "\\" in label:
            QMessageBox.information(
                self,
                "Records",
                "Enter a single folder name (no /). Nest further with Subfolder again.",
            )
            return
        try:
            folder = await create_custom_folder(
                label, parent_id=str(self._selected["id"])
            )
        except ApiError as exc:
            QMessageBox.warning(self, "Records", str(exc))
            return
        except Exception as exc:
            QMessageBox.critical(self, "Records", f"Could not create subfolder:\n{exc}")
            return
        await self.refresh()
        self._reselect({"id": folder.get("id"), "ref_key": folder.get("ref_key")})
        shown = folder.get("display_label") or folder.get("label")
        self._status.setText(f"Created subfolder “{shown}”")

    async def _rename_custom(self) -> None:
        if not self._selected or not self._selected.get("id"):
            return
        current = str(self._selected.get("label") or "")
        label, ok = QInputDialog.getText(
            self, "Rename custom folder", "Folder name:", text=current
        )
        if not ok:
            return
        label = " ".join((label or "").split())
        if not label or label == current:
            return
        try:
            folder = await rename_custom_folder(str(self._selected["id"]), label)
        except ApiError as exc:
            QMessageBox.warning(self, "Records", str(exc))
            return
        except Exception as exc:
            QMessageBox.critical(self, "Records", f"Could not rename folder:\n{exc}")
            return
        await self.refresh()
        self._reselect({"id": folder.get("id"), "ref_key": folder.get("ref_key")})
        self._status.setText(f"Renamed to “{folder.get('label')}”")

    async def _delete_custom(self) -> None:
        """Delete the folder you are IN (folder tree → Delete folder…)."""
        if not self._selected or not self._selected.get("id"):
            return
        folder = dict(self._selected)
        name = str(folder.get("display_label") or folder.get("label") or "this folder")
        fid = str(folder["id"])
        live = {str(r.get("id")): r for r in self._destinations.get("custom") or []}
        subtree = [fid]
        for row in live.values():  # parents come before children
            if str(row.get("parent_id") or "") in subtree:
                subtree.append(str(row.get("id")))
        n_files = sum(int((live.get(k) or {}).get("file_count") or 0) for k in subtree)
        size = sum(int((live.get(k) or {}).get("total_size") or 0) for k in subtree)
        subs = len(subtree) - 1
        detail = f"{n_files} file(s)" + (f" and {subs} subfolder(s)" if subs else "")
        if not ask_confirm(
            self,
            title="Delete whole folder",
            heading=f"Delete the whole folder “{name}”?",
            body=(
                f"This removes the folder itself with everything in it: {detail}.\n\n"
                "To remove only some files or one month, cancel, open the folder, "
                "tick those files or that month, and press Delete instead.\n\n"
                "Everything goes to Paperwork → Trash, where the folder can be "
                "restored whole."
            ),
            accept_label=f"Delete “{folder.get('label') or name}”",
            destructive=True,
        ):
            return
        folder["file_count"] = n_files
        folder["total_size"] = size
        await self._run_trash(
            files=[], folders=[folder], source=name, leave_folder=True
        )

    def _cut_file_ids(self) -> set[str]:
        clip = self._clip
        if not clip or clip.get("mode") != "cut":
            return set()
        return {
            str(f.get("file_id") or "").strip()
            for f in (clip.get("files") or [])
            if str(f.get("file_id") or "").strip()
        }

    def _clip_cut(self) -> None:
        ids = [
            str(r.get("id") or "")
            for r in self._selected_content_rows()
            if r.get("_row_kind") == "file" and r.get("id")
        ]
        if not ids:
            QMessageBox.information(self, "Cut", "Select file(s) first.")
            return
        self._clip = {"mode": "cut", "files": [{"file_id": i} for i in ids]}
        self._status.setText(
            f"Cut {len(ids)} file(s) — open a folder and Paste (Esc cancels)"
        )
        self._fill_table()
        self._sync_custom_actions()

    def _clip_copy(self) -> None:
        ids = [
            str(r.get("id") or "")
            for r in self._selected_content_rows()
            if r.get("_row_kind") == "file" and r.get("id")
        ]
        if not ids:
            QMessageBox.information(self, "Copy", "Select file(s) first.")
            return
        self._clip = {"mode": "copy", "files": [{"file_id": i} for i in ids]}
        self._status.setText(
            f"Copied {len(ids)} file(s) — Paste downloads a local copy, "
            "or use Download ZIP"
        )
        self._fill_table()
        self._sync_custom_actions()

    def _clear_clip(self) -> None:
        if not self._clip:
            return
        self._clip = None
        self._fill_table()
        self._sync_custom_actions()
        self._status.setText("Clipboard cleared")

    async def _clip_paste(self) -> None:
        clip = self._clip
        if not clip or not clip.get("files"):
            QMessageBox.information(
                self, "Paste", "Clipboard is empty — Cut or Copy first."
            )
            return
        ids = [
            str(f.get("file_id") or "").strip()
            for f in (clip.get("files") or [])
            if str(f.get("file_id") or "").strip()
        ]
        if not ids:
            return
        mode = str(clip.get("mode") or "cut")

        if mode == "cut":
            if not self._selected:
                QMessageBox.information(
                    self,
                    "Paste",
                    "Open a concrete folder (not All) to paste into — "
                    "like Windows Explorer.",
                )
                return
            kind = str(self._selected.get("kind") or self._kind)
            label = str(
                self._selected.get("display_label")
                or self._selected.get("label")
                or self._selected.get("ref_key")
                or "folder"
            )
            if not ask_confirm(
                self,
                title="Paste",
                heading=f"Move {len(ids)} file(s) into “{label}”?",
                body="Files leave their current Records folder and appear here.",
                accept_label="Paste",
                destructive=False,
            ):
                return
            try:
                result = await move_record_files(
                    ids,
                    kind=kind,
                    ref_key=str(self._selected.get("ref_key") or ""),
                    folder_id=str(self._selected.get("id") or ""),
                )
            except ApiError as exc:
                QMessageBox.warning(self, "Paste failed", str(exc))
                return
            except Exception as exc:
                QMessageBox.critical(self, "Paste failed", str(exc))
                return
            self._clip = None
            await self.refresh()
            skipped = int(result.get("skipped") or 0)
            self._status.setText(
                f"Moved {int(result.get('moved') or 0)} file(s) → {label}"
                + (f" · skipped {skipped}" if skipped else "")
            )
            self._sync_custom_actions()
            return

        # Copy → save duplicates to a folder on this PC
        from tahmeed.services.receipt_chase_service import fetch_receipt_file_bytes

        from tahmeed.ui.file_dialogs import get_existing_directory

        dest = await await_blocking(
            lambda: get_existing_directory(
                self, "Paste copy — save files to a folder on this PC"
            )
        )
        if not dest:
            return
        from tahmeed.ui.widgets.receipt_download import download_files_with_progress

        out = Path(dest) / "tahmeed-pasted-records"
        # Real file names from the server (not "<id>.bin"), with progress.
        ok, failed, cancelled = await download_files_with_progress(
            self,
            [{"file_id": fid} for fid in ids],
            out,
            fetch=fetch_receipt_file_bytes,
            title="Paste copy",
        )
        self._status.setText(
            ("Paste cancelled · " if cancelled else "")
            + f"Pasted {ok} copy(ies) to {out}"
            + (f" · {failed} failed" if failed else "")
        )
        self._sync_custom_actions()

    # ── Upload ────────────────────────────────────────────────────────────

    async def _upload(self) -> None:
        """Upload ▸ Files… — pick files, then the quick upload."""
        if not self._selected:
            QMessageBox.information(
                self,
                "Records",
                "Select a concrete folder (not “All”) before uploading files.",
            )
            return
        from tahmeed.ui.file_dialogs import get_open_file_names

        paths, _ = await await_blocking(
            lambda: get_open_file_names(
                self,
                "Upload to Records",
                "Documents (*.pdf *.png *.jpg *.jpeg *.gif *.webp *.bmp *.tif *.tiff "
                "*.heic *.heif *.doc *.docx *.xls *.xlsx *.csv *.txt);;All files (*.*)",
            )
        )
        if paths:
            await self._upload_files(list(paths))

    async def _upload_folder(self) -> None:
        """Upload ▸ Folder… — pick a folder; more can be added in the window."""
        from tahmeed.ui.file_dialogs import preferred_open_directory, remember_open_path

        if not self._folder_upload_allowed():
            return
        path = await await_blocking(
            lambda: QFileDialog.getExistingDirectory(
                self, "Upload a folder to Records", preferred_open_directory()
            )
        )
        if not path:
            return
        remember_open_path(path)
        await self._upload_paths([path])

    def eventFilter(self, obj, event):  # noqa: N802
        table = getattr(self, "_table", None)
        if table is not None and obj is table.viewport():
            et = event.type()
            if et in (QEvent.DragEnter, QEvent.DragMove):
                if event.mimeData().hasUrls() and self._upload_btn.isEnabled():
                    event.acceptProposedAction()
                    return True
            elif et == QEvent.Drop and event.mimeData().hasUrls():
                paths = [
                    u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()
                ]
                paths = [p for p in paths if p]
                if paths:
                    event.acceptProposedAction()
                    schedule_coro(self._upload_paths(paths))
                    return True
        return super().eventFilter(obj, event)

    async def _upload_paths(self, paths: list[str]) -> None:
        """One entry for any mix of files and folders (drop / Folder…)."""
        import os

        dirs = [p for p in paths if os.path.isdir(p)]
        files = [p for p in paths if os.path.isfile(p)]
        if not dirs:
            if not files:
                return
            if not self._selected:
                QMessageBox.information(
                    self,
                    "Records",
                    "Open a folder (not “All”) to drop files into it.",
                )
                return
            await self._upload_files(files)
            return
        await self._upload_tree(dirs, files)

    def _folder_upload_allowed(self) -> bool:
        if self._kind == "custom":
            return True
        QMessageBox.information(
            self,
            "Upload folder",
            "Folders keep their subfolders only under Custom folders.\n\n"
            "Open Custom folders (or a folder inside it) in the navigation pane, "
            "then upload the folder again.",
        )
        return False

    async def _upload_files(self, paths: list[str]) -> None:
        if not self._selected:
            return
        kind = str(self._selected.get("kind") or self._kind)
        mode = combo_grouping(self._grouping)
        file_date = upload_file_date(mode, self._file_as.date())
        sub = grouping_path_hint(mode, self._file_as.date())
        where = f"…/{sub}/" if sub else "the folder itself (no date sub-folders)"
        n = len(paths)
        with UploadBusy(
            self,
            f"Preparing {n} file(s)…\n{grouping_label(mode)} → {where}",
            title="Records upload",
            cancellable=True,
        ) as busy:
            on_progress = busy.transfer_callback(
                destination=(
                    self._current_folder_name()
                    + (f" › {sub.replace('/', ' › ')}" if sub else "")
                )
            )

            try:
                result = await upload_record_files(
                    paths,
                    kind=kind,
                    ref_key=str(self._selected.get("ref_key") or ""),
                    folder_id=str(self._selected.get("id") or ""),
                    file_date=file_date,
                    grouping=mode,
                    on_progress=on_progress,
                    should_cancel=busy.should_cancel,
                )
                total = int(result.get("total") or 0)
                dest = (result.get("destination") or {}).get("label") or kind
                got_date = str(result.get("file_date") or file_date)
                # Refresh destinations so file_count / hide-empty / the
                # remembered grouping update.
                await self.refresh()
                self._status.setText(
                    f"Uploaded {total} file(s) → {dest} · {grouping_label(mode)}"
                    + (f" · filed as {got_date} ({where})" if sub else f" ({where})")
                )
                if got_date != file_date:
                    QMessageBox.warning(
                        self,
                        "File as date",
                        f"You chose {file_date} but the server filed as {got_date}.\n"
                        "Restart/redeploy the API so File as controls YYYY/MM.",
                    )
            except (UploadCancelled, InterruptedError):
                self._status.setText("Upload cancelled — no files kept.")
                QMessageBox.information(
                    self,
                    "Upload cancelled",
                    "Upload was cancelled. Any files from this batch were removed.",
                )
            except ApiError as exc:
                QMessageBox.warning(
                    self,
                    "Upload failed",
                    f"{exc}\n\nNo files from this batch were kept.",
                )
            except Exception as exc:
                QMessageBox.critical(
                    self,
                    "Upload failed",
                    f"{exc}\n\nNo files from this batch were kept.",
                )

    # ── Upload folders (keeps the on-disk structure) ──────────────────────
    async def _upload_tree(self, dirs: list[str], files: list[str]) -> None:
        """Folders (+ any loose files): pick in the window, then upload."""
        import asyncio

        from tahmeed.services.records_folder_upload import scan_tree
        from tahmeed.ui.widgets.records_upload_dialog import RecordsUploadDialog

        if not self._folder_upload_allowed():
            return
        target = self._selected if (self._selected and self._selected.get("id")) else None
        target_id = str(target["id"]) if target else None
        target_label = (
            self._current_folder_name() if target else "Custom folders (top level)"
        )
        scans = []
        problems: list[str] = []
        with UploadBusy(self, "Reading folders…", title="Upload folder") as busy:
            for path in dirs:
                busy.update(f"Reading {path}…")
                try:
                    scans.append(await asyncio.to_thread(scan_tree, path))
                except Exception as exc:
                    problems.append(f"{path}: {exc}")
        if problems:
            QMessageBox.warning(
                self, "Upload folder", "Could not read:\n\n" + "\n".join(problems)
            )
            if not scans and not files:
                return
        dlg = RecordsUploadDialog(
            self,
            target_label=target_label,
            target_is_top=target_id is None,
            scans=scans,
            loose_files=files,
            grouping="flat",
        )
        if not await await_blocking(dlg.exec):
            return
        await self._run_folder_plan(
            dlg.plan(), target_id=target_id, target_label=target_label, mode=dlg.grouping
        )

    def _ask_batch_failed(self, where: str, count: int, exc: BaseException) -> str:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Upload folder")
        box.setText(f"Could not upload {count:,} file(s) into “{where}”.")
        box.setInformativeText(
            f"{exc}\n\nThis batch was not kept. Everything uploaded before it stays."
        )
        retry = box.addButton("Retry", QMessageBox.AcceptRole)
        skip = box.addButton("Skip this batch", QMessageBox.DestructiveRole)
        box.addButton("Stop", QMessageBox.RejectRole)
        box.setDefaultButton(retry)
        box.exec()
        clicked = box.clickedButton()
        if clicked is retry:
            return "retry"
        if clicked is skip:
            return "skip"
        return "stop"

    async def _run_folder_plan(
        self,
        plan: Any,
        *,
        target_id: str | None,
        target_label: str,
        mode: str,
    ) -> None:
        """Make the folders, then upload one batch at a time.

        Each batch is all-or-nothing on the server, so a failure or Cancel only
        loses the batch in progress — earlier folders stay uploaded.
        """
        from tahmeed.services.records_folder_upload import FolderResolver

        class _Stop(Exception):
            pass

        file_date = upload_file_date(mode, self._file_as.date())
        total_files = plan.file_count
        total_batches = len(plan.batches)
        done_files = 0
        skipped: list[str] = []
        outcome = "done"
        resolver: FolderResolver | None = None
        with UploadBusy(
            self, "Preparing folders…", title="Records upload", cancellable=True
        ) as busy:
            try:
                resolver = FolderResolver(
                    await busy.await_or_cancel(list_custom_folders()),
                    create=lambda label, parent: create_custom_folder(
                        label, parent_id=parent
                    ),
                    relist=list_custom_folders,
                )
                n_folders = len(plan.folders)
                for i, rel in enumerate(plan.folders, 1):
                    busy.update(
                        f"Creating folders… {i:,} of {n_folders:,}\n" + " › ".join(rel),
                        value=i,
                        maximum=n_folders,
                    )
                    await busy.await_or_cancel(resolver.ensure(target_id, rel))
                # Pipeline: while the server files batch N, batch N+1 is
                # already on the wire, so the line never sits idle.
                pending: tuple[Any, Any] | None = None  # (task, batch)

                async def _single(batch: Any, folder_id: str, label: str) -> None:
                    """Send + file one batch on its own (retry path)."""
                    await upload_record_files(
                        batch.paths,
                        kind="custom",
                        folder_id=folder_id,
                        file_date=file_date,
                        grouping=mode,
                        on_progress=busy.transfer_callback(destination=label),
                        should_cancel=busy.should_cancel,
                        connections=FOLDER_UPLOAD_CONNECTIONS,
                    )

                async def _raise(exc: BaseException) -> None:
                    raise exc

                async def _settle(task: Any, batch: Any) -> None:
                    """Wait for a batch being filed; on failure ask what to do."""
                    nonlocal done_files
                    where = " › ".join((target_label,) + batch.rel)
                    try:
                        await task
                        done_files += len(batch.paths)
                        return
                    except (UploadCancelled, InterruptedError):
                        raise
                    except Exception as exc:
                        if busy.should_cancel():
                            raise UploadCancelled() from exc
                        error: BaseException = exc
                    while True:
                        choice = await await_blocking(
                            lambda w=where, n=len(batch.paths), e=error: (
                                self._ask_batch_failed(w, n, e)
                            )
                        )
                        if choice == "skip":
                            skipped.append(f"{where} ({len(batch.paths):,} files)")
                            return
                        if choice == "stop":
                            raise _Stop() from error
                        try:
                            folder_id = await busy.await_or_cancel(
                                resolver.ensure(target_id, batch.rel)
                            )
                            await _single(batch, folder_id or "", f"{where}  ·  retry")
                            done_files += len(batch.paths)
                            return
                        except (UploadCancelled, InterruptedError):
                            raise
                        except Exception as exc:
                            if busy.should_cancel():
                                raise UploadCancelled() from exc
                            error = exc

                try:
                    for bi, batch in enumerate(plan.batches, 1):
                        where = " › ".join((target_label,) + batch.rel)
                        busy.raise_if_cancelled()
                        folder_id = await busy.await_or_cancel(
                            resolver.ensure(target_id, batch.rel)
                        )
                        on_progress = busy.transfer_callback(
                            destination=(
                                f"{where}  ·  batch {bi:,} of {total_batches:,}  ·  "
                                f"{done_files:,} of {total_files:,} files done"
                            )
                        )
                        try:
                            staged = await stage_record_files(
                                batch.paths,
                                on_progress=on_progress,
                                should_cancel=busy.should_cancel,
                                connections=FOLDER_UPLOAD_CONNECTIONS,
                            )
                        except (UploadCancelled, InterruptedError):
                            raise
                        except Exception as exc:
                            if busy.should_cancel():
                                raise UploadCancelled() from exc
                            staged = None
                            send_error: BaseException = exc
                        # The previous batch must be filed before the next
                        # starts filing (keeps errors in order).
                        if pending is not None:
                            prev_task, prev_batch = pending
                            pending = None
                            try:
                                await _settle(prev_task, prev_batch)
                            except BaseException:
                                # Stopping: drop what was sent for this batch.
                                if staged is not None:
                                    await staged.discard()
                                raise
                        if staged is None:
                            await _settle(_raise(send_error), batch)
                            continue
                        if staged.upload_ids is None:
                            # Old server without chunked uploads: plain path.
                            await _settle(
                                _single(batch, folder_id or "", where), batch
                            )
                            continue
                        pending = (
                            create_task(
                                finalize_record_files(
                                    staged,
                                    kind="custom",
                                    folder_id=folder_id or "",
                                    file_date=file_date,
                                    grouping=mode,
                                    should_cancel=busy.should_cancel,
                                )
                            ),
                            batch,
                        )
                    if pending is not None:
                        busy.update(
                            f"Saving the last batch on the server…\n"
                            f"{' › '.join((target_label,) + pending[1].rel)}"
                        )
                        prev_task, prev_batch = pending
                        pending = None
                        await _settle(prev_task, prev_batch)
                finally:
                    if pending is not None:
                        # Cancel / stop while a batch was filing: let it finish
                        # (it commits or rolls itself back) and count it.
                        prev_task, prev_batch = pending
                        try:
                            await prev_task
                            done_files += len(prev_batch.paths)
                        except BaseException:
                            pass
            except (UploadCancelled, InterruptedError):
                outcome = "cancelled"
            except _Stop:
                outcome = "stopped"
            except Exception as exc:
                outcome = "failed"
                skipped.append(str(exc))
        await self.refresh()
        made = resolver.created if resolver else 0
        head = (
            f"Uploaded {done_files:,} of {total_files:,} file(s) into {target_label}"
            f" · {made:,} new folder(s)"
        )
        self._status.setText(head)
        lines = [head + "."]
        if outcome == "cancelled":
            lines.append(
                "Cancelled — the batch in progress was removed; "
                "files uploaded before it stay."
            )
        elif outcome == "stopped":
            lines.append("Stopped after a failed batch; files uploaded before it stay.")
        elif outcome == "failed":
            lines.append("The upload stopped early; files uploaded before that stay.")
        if skipped:
            lines.append("\nNot uploaded:")
            lines.extend(f"• {s}" for s in skipped[:12])
            if len(skipped) > 12:
                lines.append(f"…and {len(skipped) - 12} more")
        if outcome == "done" and not skipped:
            QMessageBox.information(self, "Upload folder", "\n".join(lines))
        else:
            QMessageBox.warning(self, "Upload folder", "\n".join(lines))

    def _folder_label_for_pack(self, folder: dict[str, Any] | None = None) -> str:
        src = folder if folder is not None else self._selected
        if not src:
            kind_label = next(
                (lab for k, lab, _ in _KINDS if k == self._kind), self._kind
            )
            return f"All {kind_label}"
        return str(
            src.get("display_label")
            or src.get("label")
            or src.get("ref_key")
            or "folder"
        )

    def _pack_default_name(
        self,
        *,
        folder: dict[str, Any] | None = None,
        month_key: str = "",
        year_key: str = "",
        day_key: str = "",
    ) -> str:
        folder_label = self._folder_label_for_pack(folder)
        if folder is None and not month_key and not year_key and not day_key:
            day_key = self._day_key or ""
            month_key = self._month_key or ""
            year_key = self._year_key or ""
        month = (month_key or "").strip()
        if (day_key or "").strip():
            period = day_key.strip()
        elif month:
            period = _month_folder_label(month) if month != "unknown" else "Unknown month"
        else:
            period = _year_label(year_key) if year_key else ""
        return f"{records_zip_stem(folder_label, period)}.zip"

    def _pack_filters(
        self,
        *,
        folder: dict[str, Any] | None = None,
        month_key: str = "",
        year_key: str = "",
        include_search: bool = True,
        day_key: str = "",
    ) -> dict[str, str]:
        """Build list/pack filters for the current view or a targeted folder/month."""
        target = folder if folder is not None else self._selected
        kind = str((target or {}).get("kind") or self._kind)
        kwargs: dict[str, str] = {"kind": kind, "q": "", "ref_key": "", "folder_id": ""}
        if include_search:
            kwargs["q"] = self._search.text().strip()

        if target:
            if kind == "custom" and target.get("id"):
                kwargs["folder_id"] = str(target["id"])
            else:
                kwargs["ref_key"] = str(target.get("ref_key") or "")

        month = (month_key or "").strip()
        year = (year_key or "").strip()
        day = (day_key or "").strip()
        if folder is None and not month and not year and not day:
            # Current location: …/YYYY/MM/DD, …/YYYY/MM, …/YYYY, or the folder.
            day = self._day_key or ""
            month = self._month_key or ""
            year = self._year_key or ""
        bounds = None
        level = ""
        if day:
            bounds, level = (day, day), "day"
        elif month and month != "unknown":
            bounds, level = _month_date_bounds(month), "month"
        elif year and year != "unknown":
            bounds, level = _year_date_bounds(year), "year"
        if bounds:
            kwargs["date_from"], kwargs["date_to"] = bounds
            # Only what sits inside that period folder (see _GROUPINGS_IN).
            kwargs["grouping"] = _GROUPINGS_IN[level]
        else:
            kwargs["date_from"] = kwargs["date_to"] = ""
        return kwargs

    async def _download_pack_from_rows(
        self,
        *,
        folder_rows: list[dict[str, Any]] | None = None,
        year_rows: list[dict[str, Any]] | None = None,
        month_rows: list[dict[str, Any]] | None = None,
    ) -> None:
        folder_rows = folder_rows or []
        month_rows = month_rows or []
        if year_rows:
            await self._download_pack(year_key=str(year_rows[0].get("year_key") or ""))
            return
        if month_rows:
            first = month_rows[0]
            if first.get("_row_kind") == "day":
                await self._download_pack(day_key=str(first.get("day_key") or ""))
                return
            month_key = str(first.get("month_key") or "")
            await self._download_pack(month_key=month_key)
            return
        if folder_rows:
            folder = dict(folder_rows[0].get("folder") or {})
            await self._download_pack(folder=folder)
            return
        await self._download_pack()

    async def _download_pack(
        self,
        *,
        folder: dict[str, Any] | None = None,
        month_key: str = "",
        year_key: str = "",
        day_key: str = "",
    ) -> None:
        from tahmeed.ui.file_dialogs import get_save_file_name

        default_name = self._pack_default_name(
            folder=folder, month_key=month_key, year_key=year_key, day_key=day_key
        )
        path, _ = await await_blocking(
            lambda: get_save_file_name(
                self,
                "Save Records ZIP",
                default_name,
                "ZIP files (*.zip)",
            )
        )
        if not path:
            return

        filters = self._pack_filters(
            folder=folder, month_key=month_key, year_key=year_key, day_key=day_key
        )
        with UploadBusy(
            self,
            "Preparing download…",
            title="Download ZIP",
            cancellable=True,
        ) as busy:
            busy.update("Listing files…", value=0, maximum=100)

            rate_meter = RateMeter()
            from tahmeed.services.chunked_transfer import TransferSnapshot

            report = busy.transfer_callback(
                verb="Downloading", destination=Path(path).name
            )
            graph_shown = [False]

            def on_progress(
                files_done: int,
                files_total: int,
                bytes_done: int,
                bytes_total: int,
                phase: str,
                detail: str,
            ) -> None:
                # No raise here: Cancel flows through should_cancel, and an
                # exception inside a segment callback would count as "missing".
                if phase == "listing":
                    busy.update("Listing files…", value=0, maximum=100)
                    return
                if phase == "zipping":
                    busy.update(
                        f"Writing ZIP… {files_done}/{files_total} files",
                        value=max(files_total, 1),
                        maximum=max(files_total, 1),
                    )
                    return
                if bytes_total > 0 or graph_shown[0]:
                    # Same window as uploads: % complete, speed graph, time
                    # left, items remaining, MB transferred.
                    graph_shown[0] = True
                    total_b = max(int(bytes_total), int(bytes_done))
                    report(
                        TransferSnapshot(
                            files_done=files_done,
                            files_total=files_total,
                            bytes_done=bytes_done,
                            bytes_total=total_b,
                            current=str(detail or ""),
                            rate_bps=rate_meter.update(bytes_done),
                            phase="done" if phase == "done" else "downloading",
                        )
                    )
                    return
                # KiB keeps multi-GB totals inside Qt's 32-bit bar range.
                if bytes_total > 0:
                    value, maximum = bytes_done // 1024, max(1, bytes_total // 1024)
                else:
                    value, maximum = files_done, max(files_total, 1)
                if phase == "done":
                    busy.update(
                        f"Saved {detail}\n"
                        f"{files_done}/{files_total} files · {format_bytes(bytes_done)}",
                        value=value,
                        maximum=maximum,
                    )
                    return
                rate = rate_meter.update(bytes_done)
                line = f"{format_bytes(bytes_done)} of {format_bytes(bytes_total)}"
                if rate > 1:
                    line += f" · {format_bytes(rate)}/s"
                    eta = format_eta(max(0, bytes_total - bytes_done) / rate)
                    if eta:
                        line += f" · {eta}"
                busy.update(
                    f"Downloading {files_done}/{files_total} files"
                    + (f" · {detail}" if detail else "")
                    + f"\n{line}",
                    value=value,
                    maximum=maximum,
                )

            try:
                result = await export_records_zip_fast(
                    path,
                    kind=filters.get("kind") or self._kind,
                    ref_key=filters.get("ref_key") or "",
                    folder_id=filters.get("folder_id") or "",
                    q=filters.get("q") or "",
                    date_from=filters.get("date_from") or "",
                    date_to=filters.get("date_to") or "",
                    grouping=filters.get("grouping") or "",
                    on_progress=on_progress,
                    should_cancel=busy.should_cancel,
                )
                count = int(result.get("file_count") or 0)
                missing = int(result.get("missing") or 0)
                out_name = Path(str(result.get("path") or path)).name
                msg = f"Saved {count} file(s) → {out_name}"
                if missing:
                    msg += f" · {missing} missing"
                self._status.setText(msg)
            except (UploadCancelled, InterruptedError):
                self._status.setText("Download cancelled.")
            except ApiError as exc:
                QMessageBox.warning(self, "Pack failed", str(exc))
            except ValueError as exc:
                QMessageBox.information(self, "Download ZIP", str(exc))
            except Exception as exc:
                QMessageBox.critical(self, "Pack failed", str(exc))
