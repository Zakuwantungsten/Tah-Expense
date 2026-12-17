"""Payment Proof — design tokens and small widgets, exactly as the approved canvas.

Every colour, radius and size here comes from the canvas (Main / Upload /
Context / Register). Keep them in one place so the screens stay identical.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QStyle,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QWidget,
)

FONT = "'Segoe UI'"

PAGE_BG = "#F4F6F9"
CARD = "#FFFFFF"
BORDER = "#E5E7EB"
BORDER_SOFT = "#EEF0F3"
INPUT_BORDER = "#D1D5DB"
TEXT = "#111827"
TEXT_2 = "#374151"
TEXT_3 = "#4B5563"
MUTED = "#6B7280"
NAVY = "#1B2B4B"
PRIMARY = "#0077C5"
HEAD_BG = "#F8FAFC"
SELECTED = "#EAF3FC"
GREEN = "#15803D"
RED = "#B91C1C"
AMBER = "#B45309"
SEG_BG = "#E8ECF2"

# chip tone → (background, text)
TONES: dict[str, tuple[str, str]] = {
    "green": ("#E7F5EC", "#14632F"),
    "blue": ("#E8F1FB", "#0B4F86"),
    "amber": ("#FEF6E7", "#8A4B08"),
    "red": ("#FDECEC", "#9B1C1C"),
    "grey": ("#F3F4F6", "#374151"),
    "indigo": ("#EEF2FF", "#3730A3"),
    "dark": ("#1B2B4B", "#FFFFFF"),
    "match": ("#1F5136", "#C9F0D6"),
    "pay": ("#D7F0E0", "#14632F"),
}

# Checks row severity chips: (background, text, border)
SEVERITY: dict[str, tuple[str, str, str]] = {
    "high": ("#FDECEC", "#9B1C1C", "#F3C7C7"),
    "medium": ("#FEF6E7", "#8A4B08", "#F5DDB0"),
    "review": ("#EEF5FD", "#0B4F86", "#C9DCF2"),
}

# Register row status → chip tone (Proof column of the Register rows pane)
ROW_TONE = {
    "exact": "green",
    "strong": "green",
    "group": "blue",
    "weak": "amber",
    "waiting": "amber",
    "none": "red",
    "outside": "grey",
    "manual": "green",
}
# Money-in line kind → chip tone (Money in tab)
MONEY_TONE = {"deposit": "green", "refund": "blue", "deduct": "indigo", "unknown": "grey"}
# Register PROOF column legend dots
DOT = {
    "exact": GREEN,
    "strong": GREEN,
    "group": PRIMARY,
    "weak": AMBER,
    "waiting": AMBER,
    "none": RED,
    "outside": "#9CA3AF",
    "manual": GREEN,
}
PAY_TONE = {"linked": "green", "not_linked": "red", "internal": "grey", "not_ours": "grey"}



def money(value: float | int | None, *, signed: bool = False) -> str:
    if value is None:
        return "—"
    v = float(value)
    whole = abs(v - round(v)) < 0.005
    text = f"{abs(v):,.0f}" if whole else f"{abs(v):,.2f}"
    if v < 0:
        return "−" + text
    return ("+" + text) if signed and v > 0 else text


def chip_css(tone: str) -> str:
    bg, fg = TONES[tone]
    return (
        f"background:{bg}; color:{fg}; border:none; border-radius:9px;"
        f" padding:2px 8px; font:600 11px {FONT};"
    )


def chip(text: str, tone: str = "grey", parent: QWidget | None = None) -> QLabel:
    lab = QLabel(text, parent)
    lab.setStyleSheet(chip_css(tone))
    lab.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
    return lab


def set_chip(lab: QLabel, text: str, tone: str) -> None:
    lab.setText(text)
    lab.setStyleSheet(chip_css(tone))


def label(text: str = "", *, size: int = 12, color: str = TEXT, weight: int = 400,
          wrap: bool = False, parent: QWidget | None = None) -> QLabel:
    lab = QLabel(text, parent)
    lab.setStyleSheet(
        f"color:{color}; font:{weight} {size}px {FONT}; background:transparent; border:none;"
    )
    lab.setWordWrap(wrap)
    return lab


def _btn(text: str, css: str, parent: QWidget | None = None) -> QPushButton:
    b = QPushButton(text, parent)
    b.setCursor(Qt.PointingHandCursor)
    b.setStyleSheet(css)
    return b


def primary_button(text: str, *, size: int = 13, pad: str = "8px 14px") -> QPushButton:
    return _btn(text, (
        f"QPushButton {{ background:{PRIMARY}; color:#fff; border:none; border-radius:6px;"
        f" padding:{pad}; font:600 {size}px {FONT}; }}"
        "QPushButton:hover { background:#0067AB; }"
        "QPushButton:disabled { background:#9CC7E6; }"
    ))


def ghost_button(text: str, *, size: int = 13, pad: str = "8px 12px") -> QPushButton:
    return _btn(text, (
        f"QPushButton {{ background:#fff; color:{TEXT}; border:1px solid {INPUT_BORDER};"
        f" border-radius:6px; padding:{pad}; font:{size}px {FONT}; }}"
        "QPushButton:hover { background:#F9FAFB; }"
        f"QPushButton:disabled {{ color:#9CA3AF; background:#fff; border-color:{BORDER}; }}"
    ))


HEAD_H = 34  # one height for every control on the Proof header


def with_icon(button: QPushButton, name: str, color: str = TEXT_2, *, size: int = 16) -> QPushButton:
    """Material Design icon (qtawesome) on a button; the text stays as it is."""
    try:
        import qtawesome as qta

        button.setIcon(qta.icon(name, color=color))
        button.setIconSize(QSize(size, size))
    except Exception:  # noqa: BLE001 — an icon is decoration only
        pass
    return button


_ICON_FILES: dict[tuple[str, str, int], str] = {}


def icon_file(name: str, color: str = TEXT_3, size: int = 16) -> str:
    """A qtawesome icon saved as a PNG (for stylesheet ``image:url(...)``), cached.
    Empty string when qtawesome is unavailable."""
    key = (name, color, size)
    if key in _ICON_FILES:
        return _ICON_FILES[key]
    path = ""
    try:
        import os
        import tempfile

        import qtawesome as qta

        folder = os.path.join(tempfile.gettempdir(), "tahmeed_icons")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"{name.replace('.', '_')}_{color.lstrip('#')}_{size}.png")
        if not os.path.exists(path):
            qta.icon(name, color=color).pixmap(size * 2, size * 2).save(path, "PNG")
        path = path.replace("\\", "/")
    except Exception:  # noqa: BLE001 — decoration only
        path = ""
    _ICON_FILES[key] = path
    return path


def danger_button(text: str, *, size: int = 12, pad: str = "7px 12px") -> QPushButton:
    return _btn(text, (
        f"QPushButton {{ background:#fff; color:#9B1C1C; border:1px solid #F3C7C7;"
        f" border-radius:6px; padding:{pad}; font:{size}px {FONT}; }}"
        "QPushButton:disabled { color:#D9A3A3; border-color:#F7DCDC; }"
    ))


def later(button: QPushButton, tip: str) -> QPushButton:
    """D14: a later-phase action — shown, disabled, with a tooltip."""
    button.setEnabled(False)
    button.setToolTip(tip)
    # Disabled widgets get no hover events; keep the tooltip reachable.
    button.setAttribute(Qt.WA_AlwaysShowToolTips, True)
    return button


def card(*, border: str = BORDER, radius: int = 8, bg: str = CARD,
         name: str = "proofCard") -> QFrame:
    f = QFrame()
    f.setObjectName(name)
    f.setStyleSheet(
        f"QFrame#{name} {{ background:{bg}; border:1px solid {border}; border-radius:{radius}px; }}"
    )
    return f


def vline(height: int = 18) -> QFrame:
    f = QFrame()
    f.setFixedSize(1, height)
    f.setStyleSheet(f"background:{INPUT_BORDER}; border:none;")
    return f


def hbox(*widgets: QWidget, spacing: int = 6, margins: tuple[int, int, int, int] = (0, 0, 0, 0)) -> QHBoxLayout:
    lay = QHBoxLayout()
    lay.setContentsMargins(*margins)
    lay.setSpacing(spacing)
    for w in widgets:
        lay.addWidget(w)
    return lay


TABLE_CSS = (
    f"QTableWidget {{ background:#fff; border:none; color:{TEXT}; font:12px {FONT};"
    f" gridline-color:transparent; selection-background-color:{SELECTED};"
    f" selection-color:{TEXT}; outline:0; }}"
    f"QTableWidget::item {{ border-bottom:1px solid {BORDER_SOFT}; padding:0 8px; }}"
    f"QTableWidget::item:selected {{ background:{SELECTED}; color:{TEXT}; }}"
    f"QHeaderView::section {{ background:{HEAD_BG}; color:{TEXT_3}; font:600 12px {FONT};"
    f" border:none; border-bottom:1px solid {BORDER}; padding:4px 8px; }}"
)
# Compact rows (Proof tables): 12px text + 20px chips fit in 25px.
ROW_HEIGHT = 25
HEADER_HEIGHT = 27

ROLE_TONE = Qt.UserRole + 1   # chip tone for chip cells
ROLE_KEY = Qt.UserRole + 2    # row id / payment ref on column 0
ROLE_BOLD_SELECTED = Qt.UserRole + 3


def style_table(t: QTableWidget) -> None:
    t.setStyleSheet(TABLE_CSS)
    t.setShowGrid(False)
    t.verticalHeader().setVisible(False)
    t.verticalHeader().setDefaultSectionSize(ROW_HEIGHT)
    t.horizontalHeader().setHighlightSections(False)
    t.horizontalHeader().setFixedHeight(HEADER_HEIGHT)
    t.setSelectionBehavior(QTableWidget.SelectRows)
    t.setEditTriggers(QTableWidget.NoEditTriggers)
    t.setFocusPolicy(Qt.NoFocus)
    t.setWordWrap(False)
    t.setHorizontalScrollMode(QTableWidget.ScrollPerPixel)
    t.setVerticalScrollMode(QTableWidget.ScrollPerPixel)


class ChipDelegate(QStyledItemDelegate):
    """Paints the cell text as a pill chip (fast: no widget per cell)."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        tone = index.data(ROLE_TONE)
        if not tone:
            super().paint(painter, option, index)
            return
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        opt.text = ""
        style = opt.widget.style() if opt.widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        bg, fg = TONES.get(tone, TONES["grey"])
        font = QFont("Segoe UI")
        font.setPixelSize(11)
        font.setWeight(QFont.DemiBold)
        fm = QFontMetrics(font)
        w = fm.horizontalAdvance(text) + 16
        h = fm.height() + 4
        r = option.rect
        rect = QRectF(r.left() + 8, r.top() + (r.height() - h) / 2, min(w, r.width() - 10), h)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(bg))
        painter.drawRoundedRect(rect, h / 2, h / 2)
        painter.setPen(QColor(fg))
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignCenter, fm.elidedText(text, Qt.ElideRight, int(rect.width()) - 8))
        painter.restore()


class BoldWhenSelectedDelegate(QStyledItemDelegate):
    """Canvas: the selected row's truck / ref is bold."""

    def initStyleOption(self, option: QStyleOptionViewItem, index) -> None:
        super().initStyleOption(option, index)
        if option.state & QStyle.State_Selected:
            option.font.setBold(True)


def drop(w: QWidget) -> None:
    """Remove a widget now (``deleteLater`` alone leaves it painted until the
    event loop runs, so it floats over the new content)."""
    w.hide()
    w.setParent(None)
    w.deleteLater()
