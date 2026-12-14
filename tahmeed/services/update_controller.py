"""Qt coordinator for conservative, non-blocking desktop update checks.

Checks run at launch, right after sign-in, and every 30 minutes while the app
is open. Inside the dashboard a small VS Code-style toast announces the
update; on the sign-in screen (or for a required update) the full dialog
opens directly.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QApplication, QWidget

from tahmeed.config import UPDATE_MANIFEST_URL
from tahmeed.services.update_service import (
    UpdateInfo,
    check_for_update,
    install_on_exit_path,
)
from tahmeed.ui.dialogs.update_dialog import UpdateDialog


class UpdateController(QObject):
    # Short delay so the login UI paints first, then prompt like VS Code / Cursor.
    STARTUP_DELAY_MS = 2_500
    # Releases published while the app is open show up within half an hour.
    CHECK_INTERVAL_MS = 30 * 60 * 1000

    def __init__(
        self,
        request_install: Callable[[str], None],
        parent=None,
        *,
        host_window: Callable[[], QWidget | None] | None = None,
    ):
        super().__init__(parent)
        self._request_install = request_install
        # Returns the signed-in dashboard window, or None on the login screen.
        self._host_window = host_window or (lambda: None)
        self._checking = False
        self._dialog: UpdateDialog | None = None
        self._toast = None
        # Version the user chose "Later" for; not shown again this session
        # unless a newer version appears.
        self._dismissed_version: str | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(self.CHECK_INTERVAL_MS)
        self._timer.timeout.connect(self.check_now)

    def start(self) -> None:
        if not UPDATE_MANIFEST_URL:
            return
        QTimer.singleShot(self.STARTUP_DELAY_MS, self.check_now)
        self._timer.start()

    def check_now(self) -> None:
        if not UPDATE_MANIFEST_URL:
            return
        if self._checking or self._dialog is not None:
            return
        self._checking = True
        asyncio.ensure_future(self._check())

    async def _check(self) -> None:
        try:
            info = await check_for_update()
        except Exception:
            # Background checks are intentionally quiet. The next periodic check
            # retries; no untrusted network text is shown to the user.
            return
        finally:
            self._checking = False
        if info is None or self._dialog is not None:
            return
        if self._already_staged_for_exit(info):
            return
        if not info.required and info.version == self._dismissed_version:
            return

        host = self._host_window()
        if host is not None and host.isVisible() and not info.required:
            self._show_toast(host, info)
        else:
            self._open_dialog(info)

    @staticmethod
    def _already_staged_for_exit(info: UpdateInfo) -> bool:
        try:
            staged = install_on_exit_path()
        except Exception:
            return False
        return staged is not None and staged.name == info.artifact.name

    # ── In-app toast ────────────────────────────────────────────────────
    def _show_toast(self, host: QWidget, info: UpdateInfo) -> None:
        from tahmeed.ui.widgets.update_toast import UpdateToast

        if self._toast is not None:
            if self._toast.parent() is host and self._toast.version == info.version:
                self._toast.raise_()
                return
            self._close_toast()
        toast = UpdateToast(host, info.version)
        toast.update_clicked.connect(lambda i=info: self._toast_update(i))
        toast.dismissed.connect(lambda v=info.version: self._toast_dismissed(v))
        toast.destroyed.connect(self._toast_destroyed)
        self._toast = toast
        toast.popup()

    def _toast_update(self, info: UpdateInfo) -> None:
        self._close_toast()
        self._open_dialog(info)

    def _toast_dismissed(self, version: str) -> None:
        self._dismissed_version = version
        self._close_toast()

    def _toast_destroyed(self, *_args) -> None:
        self._toast = None

    def _close_toast(self) -> None:
        toast, self._toast = self._toast, None
        if toast is not None:
            try:
                toast.hide()
                toast.deleteLater()
            except RuntimeError:
                pass

    # ── Full dialog ─────────────────────────────────────────────────────
    def _open_dialog(self, info: UpdateInfo) -> None:
        if self._dialog is not None:
            self._dialog.raise_()
            self._dialog.activateWindow()
            return
        self._close_toast()
        app = QApplication.instance()
        parent = self._host_window() or (app.activeWindow() if app is not None else None)
        self._dialog = UpdateDialog(info, parent)
        self._dialog.restart_requested.connect(self._on_restart_requested)
        self._dialog.rejected.connect(
            lambda v=info.version: setattr(self, "_dismissed_version", v)
        )
        self._dialog.finished.connect(self._dialog_finished)
        self._dialog.show()

    def _on_restart_requested(self, path: str) -> None:
        if self._dialog is not None:
            self._dialog.accept()
        self._request_install(path)

    def _dialog_finished(self) -> None:
        if self._dialog is not None:
            self._dialog.deleteLater()
            self._dialog = None
