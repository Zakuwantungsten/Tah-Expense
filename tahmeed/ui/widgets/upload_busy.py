"""Modal branded busy dialog for file upload / Excel parse work."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Coroutine
from typing import Any, Optional, TypeVar

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from tahmeed.ui.widgets.brand_loader import BrandLoaderPanel

_T = TypeVar("_T")
_BLUE = "#0077C5"
_INK = "#0F172A"
_MUTED = "#64748B"


class UploadCancelled(Exception):
    """User cancelled an UploadBusy operation."""


def _fmt_mb(n: float) -> str:
    from tahmeed.services.chunked_transfer import format_bytes

    return format_bytes(n)


def _fmt_clock(seconds: float) -> str:
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


class _SpeedGraph(QWidget):
    """Windows-copy-dialog style throughput chart.

    X axis = how far the transfer is (0–100 %), Y = speed. The finished part
    is tinted, the speed history is a filled area, and a dashed line marks
    the current speed.
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(104)
        self._points: list[tuple[float, float]] = []
        self._fraction = 0.0
        self._rate = 0.0
        self._peak = 0.0

    @property
    def peak(self) -> float:
        return self._peak

    def push(self, fraction: float, rate: float) -> None:
        fraction = max(0.0, min(1.0, float(fraction)))
        rate = max(0.0, float(rate))
        if rate > 0:
            if not self._points or fraction - self._points[-1][0] >= 0.004:
                self._points.append((fraction, rate))
            else:
                f0, r0 = self._points[-1]
                self._points[-1] = (f0, r0 * 0.6 + rate * 0.4)
            self._peak = max(self._peak, rate)
        self._fraction = max(self._fraction, fraction)
        self._rate = rate
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.fillRect(r, QColor("#F8FAFC"))
        # Finished share of the transfer
        done = QRectF(r.left(), r.top(), r.width() * self._fraction, r.height())
        p.fillRect(done, QColor(0, 119, 197, 26))
        grid = QPen(QColor("#E2E8F0"))
        grid.setWidthF(1.0)
        p.setPen(grid)
        for i in range(1, 10):
            x = r.left() + r.width() * i / 10
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
        for i in range(1, 4):
            y = r.top() + r.height() * i / 4
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))

        top = max(self._peak * 1.25, 1.0)
        usable = r.height() - 22  # keep room for the speed caption

        def _y(rate: float) -> float:
            return r.bottom() - (rate / top) * usable

        if self._points:
            area = QPainterPath(QPointF(r.left(), r.bottom()))
            line = QPainterPath()
            for i, (f, rate) in enumerate(self._points):
                pt = QPointF(r.left() + r.width() * f, _y(rate))
                area.lineTo(pt)
                if i == 0:
                    line.moveTo(pt)
                else:
                    line.lineTo(pt)
            last_x = r.left() + r.width() * self._points[-1][0]
            area.lineTo(QPointF(last_x, r.bottom()))
            area.closeSubpath()
            p.fillPath(area, QColor(0, 119, 197, 70))
            pen = QPen(QColor(_BLUE))
            pen.setWidthF(1.8)
            p.setPen(pen)
            p.drawPath(line)

        if self._rate > 0:
            y = _y(self._rate)
            dash = QPen(QColor(_INK))
            dash.setStyle(Qt.DashLine)
            dash.setWidthF(1.0)
            p.setPen(dash)
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            caption = f"Speed: {_fmt_mb(self._rate)}/s"
            font = QFont("Segoe UI", 9)
            font.setBold(True)
            p.setFont(font)
            fm = p.fontMetrics()
            tw = fm.horizontalAdvance(caption) + 12
            box = QRectF(r.right() - tw - 6, max(r.top() + 2, y - fm.height() - 4), tw, fm.height() + 2)
            p.fillRect(box, QColor(255, 255, 255, 220))
            p.setPen(QColor(_INK))
            p.drawText(box, Qt.AlignCenter, caption)

        p.setPen(QColor("#CBD5E1"))
        p.drawRect(r)
        p.end()


class _TransferView(QWidget):
    """Explorer-style transfer panel: headline, % complete, graph, details."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._started = time.monotonic()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        self.headline = QLabel("")
        self.headline.setWordWrap(True)
        self.headline.setStyleSheet(
            f"color:{_MUTED}; font-size:12px; font-family:'Segoe UI';"
        )
        lay.addWidget(self.headline)

        self.percent = QLabel("0% complete")
        self.percent.setStyleSheet(
            f"color:{_INK}; font-size:22px; font-family:'Segoe UI Semilight','Segoe UI';"
        )
        lay.addWidget(self.percent)
        # Text keeps its natural height; only the graph absorbs spare space
        # (otherwise the dialog's extra height opened big gaps between lines).
        for label in (self.headline, self.percent):
            label.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        lay.addSpacing(6)

        self.graph = _SpeedGraph(self)
        # Fixed, compact height (was ~185px stretched) so the chart stays small.
        self.graph.setFixedHeight(96)
        self.graph.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        lay.addWidget(self.graph)
        lay.addSpacing(6)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(4)
        self._values: dict[str, QLabel] = {}
        for row, key in enumerate(
            ("Name", "Time remaining", "Items remaining", "Transferred", "Elapsed")
        ):
            k = QLabel(f"{key}:")
            k.setStyleSheet(f"color:{_MUTED}; font-size:12px; font-family:'Segoe UI';")
            v = QLabel("—")
            v.setStyleSheet(f"color:{_INK}; font-size:12px; font-family:'Segoe UI';")
            v.setTextInteractionFlags(Qt.TextSelectableByMouse)
            grid.addWidget(k, row, 0, Qt.AlignLeft | Qt.AlignTop)
            grid.addWidget(v, row, 1)
            self._values[key] = v
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        lay.addStretch(1)

    def value(self, key: str) -> str:
        return self._values[key].text()

    def apply(self, snap: Any, *, verb: str, destination: str) -> None:
        from tahmeed.services.chunked_transfer import elide_name, format_eta

        total = max(0, int(snap.bytes_total))
        done = max(0, min(int(snap.bytes_done), total or int(snap.bytes_done)))
        fraction = (done / total) if total else (
            snap.files_done / snap.files_total if snap.files_total else 0.0
        )
        items = f"{snap.files_total} item{'s' if snap.files_total != 1 else ''}"
        where = f" to {destination}" if destination else ""
        phase = str(snap.phase or "")
        if phase == "finishing":
            self.headline.setText(f"Saving {items}{where} on the server…")
            self.percent.setText(f"Uploaded · saving ({_fmt_clock(snap.phase_seconds)})")
        elif phase == "done":
            self.headline.setText(f"{verb} {items}{where}")
            self.percent.setText("Done")
        else:
            self.headline.setText(f"{verb} {items}{where}")
            self.percent.setText(f"{int(fraction * 100)}% complete")

        rate = float(snap.rate_bps or 0.0) if phase in ("uploading", "downloading") else 0.0
        self.graph.push(fraction, rate)

        waiting = (
            phase == "uploading"
            and getattr(snap, "awaiting_server", 0) > 0
            and getattr(snap, "idle_seconds", 0.0) >= 2.0
        )
        name = elide_name(snap.current, 48) if snap.current else "—"
        if waiting:
            name = f"Waiting for the server to confirm… ({_fmt_clock(snap.idle_seconds)})"
        self._values["Name"].setText(name)
        if phase == "finishing":
            eta = "Saving on the server"
        elif phase == "done":
            eta = "—"
        else:
            eta = format_eta(snap.eta_seconds).replace(" left", "") or "Calculating…"
            eta = eta[:1].upper() + eta[1:]
        self._values["Time remaining"].setText(eta)
        left_files = max(0, snap.files_total - snap.files_done)
        self._values["Items remaining"].setText(
            f"{left_files} ({_fmt_mb(max(0, total - done))})"
        )
        moved = f"{_fmt_mb(done)} of {_fmt_mb(total)}"
        if self.graph.peak > 0:
            moved += f" · peak {_fmt_mb(self.graph.peak)}/s"
        self._values["Transferred"].setText(moved)
        self._values["Elapsed"].setText(_fmt_clock(time.monotonic() - self._started))


class _BusyDialog(QDialog):
    """Lightweight stand-in for QProgressDialog with branded visuals."""

    canceled = Signal()

    def __init__(
        self,
        parent: Optional[QWidget],
        message: str,
        *,
        title: str,
        cancellable: bool,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModal)
        # Size before first show so Windows never paints a tiny empty title-bar
        # frame (min/max/close) for one frame while the layout settles.
        self.setMinimumWidth(440)
        self.setMinimumHeight(250)
        self.resize(460, 290)
        self.setStyleSheet(
            "QDialog { background: #FFFFFF; color: #111827; }"
            "QPushButton {"
            "  background: #FFFFFF; color: #111827; border: 1px solid #D1D5DB;"
            "  border-radius: 5px; padding: 6px 16px; min-width: 72px;"
            "  min-height: 28px; font-size: 13px;"
            "}"
            "QPushButton:hover { background: #F3F4F6; }"
            # Same Cancel style as the app's form dialogs (Manage Items etc.).
            "QPushButton#busyCancel {"
            "  background: #FFFFFF; color: #111827; border: 1px solid #E5E7EB;"
            "  border-radius: 5px; padding: 0 18px; min-width: 0px;"
            # Height lives here: a stylesheet min-height overrides setFixedHeight.
            "  min-height: 32px; max-height: 32px;"
            "  font-size: 13px; font-family: 'Segoe UI';"
            "}"
            "QPushButton#busyCancel:hover { background: #F4F6F8; }"
            "QPushButton#busyCancel:pressed { background: #E5E7EB; }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)

        # opaque=True: translucent panels paint blank inside Windows QDialogs.
        self._panel = BrandLoaderPanel(
            self, message, mark_width=140, show_progress=True, opaque=True
        )
        # Start in determinate 0% so the bar + percentage are never blank.
        self._panel.set_progress(value=0, maximum=100)
        root.addWidget(self._panel)

        self._cancel_btn: Optional[QPushButton] = None
        if cancellable:
            row = QHBoxLayout()
            row.addStretch(1)
            self._cancel_btn = QPushButton("Cancel", self)
            self._cancel_btn.setObjectName("busyCancel")
            self._cancel_btn.setCursor(Qt.PointingHandCursor)
            self._cancel_btn.clicked.connect(self.canceled.emit)
            row.addWidget(self._cancel_btn)
            root.addLayout(row)

        self._was_canceled = False
        self._maximum = 100
        self._value = 0
        self._transfer: Optional[_TransferView] = None
        self._root = root

    def transfer_view(self) -> Optional[_TransferView]:
        return self._transfer

    def show_transfer(self, snap: Any, *, verb: str, destination: str) -> None:
        """Switch to the Explorer-style transfer layout (first call) and update."""
        if self._transfer is None:
            self._transfer = _TransferView(self)
            self._panel.hide()
            self._root.insertWidget(0, self._transfer, 1)
            self.setMinimumWidth(540)
            self._transfer.apply(snap, verb=verb, destination=destination)
            # Size to the content so the Cancel button is never clipped.
            # Show first: Qt only shows a widget added to a visible parent
            # later, and hidden widgets count as zero height.
            self._transfer.show()
            self._root.invalidate()
            self._root.activate()
            need = self._root.totalSizeHint().height()
            self.setMinimumHeight(need)
            self.resize(max(self.width(), 560), need)
            return
        self._transfer.apply(snap, verb=verb, destination=destination)

    def labelText(self) -> str:
        if self._transfer is not None and not self._panel.isVisible():
            return self._transfer.percent.text()
        return self._panel.display_text()

    def setLabelText(self, text: str) -> None:
        if self._transfer is not None:
            # Plain status after a transfer (e.g. "Cancelling…"): show it
            # in the headline instead of swapping layouts back.
            self._transfer.headline.setText(text.replace("\n", " · "))
            return
        self._panel.set_message(text)
        self._fit_height()

    def _fit_height(self) -> None:
        """Grow (never shrink) so wrapped progress lines are not clipped."""
        try:
            layout = self.layout()
            if layout is None:
                return
            layout.activate()
            need = (
                layout.totalHeightForWidth(self.width())
                if layout.hasHeightForWidth()
                else layout.totalSizeHint().height()
            )
            need = max(need, layout.totalSizeHint().height())
            if need > self.height():
                self.resize(self.width(), need)
        except (RuntimeError, AttributeError):
            pass

    def setMaximum(self, maximum: int) -> None:
        self._maximum = max(0, int(maximum))
        self._panel.set_progress(value=self._value, maximum=self._maximum)

    def maximum(self) -> int:
        return self._maximum

    def setValue(self, value: int) -> None:
        self._value = max(0, int(value))
        if self._maximum > 0:
            self._panel.set_progress(value=self._value, maximum=self._maximum)
        else:
            self._panel.set_progress(value=self._value, maximum=0)

    def wasCanceled(self) -> bool:
        return self._was_canceled

    def setCancelButton(self, button: Optional[QPushButton]) -> None:
        if button is None and self._cancel_btn is not None:
            self._cancel_btn.hide()
            self._cancel_btn.setEnabled(False)

    def setCancelButtonText(self, text: str) -> None:
        if self._cancel_btn is not None:
            self._cancel_btn.setText(text)

    def mark_canceled(self) -> None:
        self._was_canceled = True

    def reset(self) -> None:
        self._value = 0
        self._maximum = 100
        self._panel.reset_progress()
        self._panel.set_progress(value=0, maximum=100)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._panel.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._panel.stop()
        super().hideEvent(event)


class UploadBusy:
    """Show a branded progress dialog while an upload is processed.

    Use as a context manager around parse / staging work so the user always
    sees that the system is busy before any preview or result appears.

    Pass ``cancellable=True`` for a Cancel button. ``should_cancel`` is safe
    to call from a worker thread; ``raise_if_cancelled`` / ``await_or_cancel``
    belong on the UI / asyncio thread.

    Call ``update(message, value=…, maximum=…)`` to drive the percentage bar
    (sidebar blue ``#0077C5``).
    """

    def __init__(
        self,
        parent: Optional[QWidget],
        message: str = "Processing upload…",
        *,
        title: str = "Upload",
        cancellable: bool = False,
    ) -> None:
        self._cancellable = cancellable
        self._cancel_event = threading.Event()
        self._closing = False
        self._dlg = _BusyDialog(
            parent,
            message,
            title=title,
            cancellable=cancellable,
        )
        if cancellable:
            self._dlg.canceled.connect(self._on_canceled)

    def _on_canceled(self) -> None:
        if self._closing:
            return
        self._cancel_event.set()
        self._dlg.mark_canceled()
        self._dlg.setLabelText("Cancelling…")
        self._dlg.setCancelButton(None)

    def should_cancel(self) -> bool:
        """Thread-safe: True after the user clicks Cancel."""
        return self._cancel_event.is_set()

    def raise_if_cancelled(self) -> None:
        if self.should_cancel() or (
            self._cancellable and not self._closing and self._dlg.wasCanceled()
        ):
            self._cancel_event.set()
            raise UploadCancelled()

    async def tick(self) -> None:
        """Yield to Qt so the overlay can paint; raise if cancelled."""
        self.raise_if_cancelled()
        await asyncio.sleep(0)
        self.raise_if_cancelled()

    async def await_or_cancel(self, coro: Coroutine[Any, Any, _T]) -> _T:
        """Await *coro*, aborting soon after Cancel is clicked."""
        from tahmeed.ui.async_utils import create_task

        try:
            self.raise_if_cancelled()
        except UploadCancelled:
            coro.close()
            raise
        task = create_task(coro)
        try:
            while True:
                if self.should_cancel():
                    task.cancel()
                    try:
                        await task
                    except (asyncio.CancelledError, Exception):
                        pass
                    raise UploadCancelled()
                done, _ = await asyncio.wait({task}, timeout=0.12)
                if task in done:
                    return task.result()
        except UploadCancelled:
            raise
        except asyncio.CancelledError:
            if not task.done():
                task.cancel()
            raise

    def _pump(self) -> None:
        """Let the dialog paint.

        Outside an asyncio Task this processes Qt events. Inside a Task
        ``processEvents`` is skipped (it would step other tasks under Python
        3.14 / qasync), so fall back to a synchronous ``repaint`` — the caller
        should also ``await tick()`` between chunks of blocking work so the
        animation and percentage actually advance.
        """
        from tahmeed.ui.async_utils import in_running_task, safe_process_events

        if in_running_task():
            try:
                if self._dlg.isVisible():
                    self._dlg.repaint()
            except RuntimeError:
                pass
            return
        safe_process_events()

    def __enter__(self) -> "UploadBusy":
        # Layout + size first, then show — avoids a one-frame tiny HWND flash.
        self._dlg.adjustSize()
        if self._dlg.width() < 440 or self._dlg.height() < 250:
            self._dlg.resize(460, 290)
        self._dlg.show()
        self._pump()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def update(
        self,
        message: str,
        *,
        value: Optional[int] = None,
        maximum: Optional[int] = None,
    ) -> None:
        if self.should_cancel():
            return
        if maximum is not None:
            self._dlg.setMaximum(max(0, maximum))
        if value is not None:
            self._dlg.setValue(max(0, value))
        self._dlg.setLabelText(message)
        self._pump()

    def transfer_callback(
        self, *, verb: str = "Uploading", suffix: str = "", destination: str = ""
    ):
        """``on_progress`` for chunked transfers.

        Drives the Windows-style transfer panel: % complete, live speed graph,
        name / time remaining / items remaining / transferred. *destination*
        (or the older *suffix*) is shown as "Uploading N items to …".
        """
        where = (destination or suffix or "").strip()

        def _on_progress(snap) -> None:
            if self.should_cancel():
                return
            self._dlg.show_transfer(snap, verb=verb, destination=where)
            self._pump()

        return _on_progress

    def close(self) -> None:
        self._closing = True
        if self._cancellable:
            try:
                self._dlg.canceled.disconnect(self._on_canceled)
            except (RuntimeError, TypeError):
                pass
        self._dlg.reset()
        self._dlg.hide()
        self._dlg.close()


async def await_with_busy(
    parent: Optional[QWidget],
    coro: Coroutine[Any, Any, _T],
    *,
    title: str,
    message: str,
) -> _T:
    """Await a single server call behind the progress window with Cancel.

    For downloads the server builds in one go (ZIP packs) where no byte
    progress is available — the user sees the window instead of a plain
    wait. Raises ``UploadCancelled`` when Cancel is clicked.
    """
    with UploadBusy(parent, message, title=title, cancellable=True) as busy:
        return await busy.await_or_cancel(coro)
