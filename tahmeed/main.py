import sys
import asyncio
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import qasync
from PySide6.QtCore import QLockFile, QTimer
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QMessageBox

from tahmeed.config import APP_NAME, APP_VERSION

if TYPE_CHECKING:
    from tahmeed.ui.login import LoginWindow
    from tahmeed.ui.main_window import MainWindow

WINDOWS_APP_MUTEX = "TahmeedExpense.A3F1C2D4-5E6F-4A7B-8C9D-0E1F2A3B4C5D"


def _acquire_windows_app_mutex() -> tuple[object | None, bool]:
    """Create the named mutex Inno Setup uses to detect a running app."""
    if sys.platform != "win32":
        return None, False
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_bool
    handle = kernel32.CreateMutexW(None, False, WINDOWS_APP_MUTEX)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    already_exists = ctypes.get_last_error() == 183
    if already_exists:
        kernel32.CloseHandle(handle)
        return None, True
    return handle, False


def _release_windows_app_mutex(handle: object | None) -> None:
    if sys.platform == "win32" and handle is not None:
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_bool
        kernel32.CloseHandle(handle)


def _return_to_login(login: "LoginWindow", window: "MainWindow", open_windows: list) -> None:
    login.clear_fields()
    # Keep a top-level window visible before closing the dashboard; otherwise
    # Qt's default last-window behavior exits the process.
    login.show()
    window._force_close = True
    window.close()
    if window in open_windows:
        open_windows.remove(window)


def _log_async_exception(loop, context: dict) -> None:
    """Write asyncio callback / orphaned-task errors to desktop.log.

    The packaged app has no console, so the default handler's output is lost.
    """
    import logging

    exc = context.get("exception")
    logging.getLogger("tahmeed.async").error(
        "asyncio: %s",
        context.get("message") or "unhandled error",
        exc_info=(type(exc), exc, exc.__traceback__) if exc is not None else None,
    )
    loop.default_exception_handler(context)


def _launch_verified_installer(installer: Path) -> bool:
    """Launch only the installer currently represented by valid ready metadata."""
    from tahmeed.services.update_service import (
        mark_update_launched,
        recover_ready_update,
    )

    verified = recover_ready_update()
    if verified is None or verified.resolve() != installer.resolve():
        return False
    subprocess.Popen(
        [
            str(verified),
            "/SILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
            "/RELAUNCH=1",
        ],
        cwd=str(verified.parent),
        shell=False,
        close_fds=True,
    )
    # Clear install-on-exit so the upgraded app cannot re-run this installer
    # on its next normal exit (which looked like "new then old" reinstalls).
    mark_update_launched()
    return True


def _set_app_icon(app: QApplication) -> None:
    """Set the app/window icon with sizes Windows taskbar can use without blur."""
    from PySide6.QtCore import QSize, Qt
    from PySide6.QtGui import QIcon, QPixmap

    # Prefer multi-size .ico; also inject explicit small pixmaps from the PNG
    # so Qt/Windows do not downscale a single 256px bitmap for the taskbar.
    ico_candidates: list[Path] = []
    png_candidates: list[Path] = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        meipass = Path(sys._MEIPASS)
        ico_candidates.extend(
            [
                meipass / "tahmeed" / "assets" / "app.ico",
            ]
        )
        png_candidates.extend(
            [
                meipass / "tahmeed" / "assets" / "app_icon.png",
            ]
        )
    root = Path(__file__).resolve().parent
    ico_candidates.append(root / "assets" / "app.ico")
    png_candidates.extend(
        [
            root / "assets" / "app_icon.png",
            root.parent / "logo.png",
        ]
    )

    icon = QIcon()
    for path in ico_candidates:
        if path.is_file():
            loaded = QIcon(str(path))
            if not loaded.isNull():
                icon = loaded
                break

    png_path = next((p for p in png_candidates if p.is_file()), None)
    if png_path is not None:
        master = QPixmap(str(png_path))
        if not master.isNull():
            for edge in (16, 24, 32, 48, 64, 128, 256):
                scaled = master.scaled(
                    QSize(edge, edge),
                    Qt.KeepAspectRatio,
                    Qt.SmoothTransformation,
                )
                if not scaled.isNull():
                    icon.addPixmap(scaled)

    if not icon.isNull():
        app.setWindowIcon(icon)


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    app.setStyle("Fusion")
    from tahmeed.ui.dialog_theme import install_dialog_theme

    install_dialog_theme(app)
    _set_app_icon(app)

    # Show brand splash immediately so the desktop icon click isn't a blank wait.
    from tahmeed.ui.splash import SplashScreen

    splash = SplashScreen()
    splash.show_centered()
    splash.set_status("Starting…")

    from tahmeed.services.api_client import api_client, close_api
    from tahmeed.services.update_controller import UpdateController
    from tahmeed.services.update_service import (
        cleanup_applied_update,
        install_on_exit_path,
        recover_ready_update,
        update_root,
    )
    from tahmeed.ui.login import LoginWindow

    splash.set_status("Preparing…")
    from tahmeed.logging_setup import setup_logging
    from tahmeed.services.attachment_service import purge_stale_staging

    setup_logging()
    purge_stale_staging(max_age_hours=24.0)
    cleanup_applied_update()

    lock_path = update_root().parent / "desktop.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    app_lock = QLockFile(str(lock_path))
    app_lock.setStaleLockTime(30_000)
    if not app_lock.tryLock(100):
        splash.close()
        QMessageBox.information(
            None,
            APP_NAME,
            f"{APP_NAME} is already running. Use the existing window.",
        )
        return
    windows_mutex, already_running = _acquire_windows_app_mutex()
    if already_running:
        splash.close()
        app_lock.unlock()
        QMessageBox.information(
            None,
            APP_NAME,
            f"{APP_NAME} is already running. Use the existing window.",
        )
        return

    from tahmeed.ui.async_utils import make_event_loop

    loop = make_event_loop(app)
    asyncio.set_event_loop(loop)
    loop.set_exception_handler(_log_async_exception)

    # Keep a reference so the GC doesn't collect the window
    _open_windows: list = []
    pending_installer: list[Path] = []
    install_request_running = False

    splash.set_status("Loading sign-in…")
    login = LoginWindow()

    async def _prepare_and_exit(path: str) -> None:
        nonlocal install_request_running
        if install_request_running:
            return
        install_request_running = True
        try:
            verified = recover_ready_update()
            if verified is None or verified.resolve() != Path(path).resolve():
                return
            for window in list(_open_windows):
                if not await window.prepare_to_leave():
                    return
            pending_installer[:] = [verified]
            for window in list(_open_windows):
                window._force_close = True
                window.close()
            app.quit()
        finally:
            install_request_running = False

    def request_install(path: str) -> None:
        asyncio.ensure_future(_prepare_and_exit(path))

    def _dashboard_window():
        # Newest visible dashboard; None while only the login screen is up.
        for window in reversed(_open_windows):
            if window.isVisible():
                return window
        return None

    update_controller = UpdateController(
        request_install, app, host_window=_dashboard_window
    )
    update_controller.start()

    def on_login_success(user):
        # Defer dashboard build until AFTER LoginWindow._do_login finishes.
        # Building MainWindow inside that task schedules sidebar/overview loads;
        # splash processEvents() then tries to run them while login is still
        # current — Python 3.14 raises and leaves the UI half-initialized so
        # later sidebar navigation can tear down the process.
        QTimer.singleShot(0, lambda u=user: _open_dashboard(u))

    def _open_dashboard(user):
        # Brand splash covers the dashboard build so sign-in never looks frozen.
        # Cost is negligible vs constructing MainWindow / role dashboards.
        from tahmeed.ui.main_window import MainWindow
        from tahmeed.ui.splash import SplashScreen

        login.hide()
        # Reuse the splash LoginWindow opened when Sign In was pressed, so the
        # whole wait (password check → dashboard) is one continuous screen.
        loading = login.take_signin_splash()
        if loading is None:
            loading = SplashScreen()
            loading.show_centered()
        role = (getattr(user, "role", "") or "").replace("_", " ").title() or "workspace"
        loading.set_status(f"Opening {role} dashboard…")

        win = MainWindow(user)
        _open_windows.append(win)

        from tahmeed.services.connectivity_service import connectivity_monitor

        connectivity_monitor.start()
        from tahmeed.ui.async_utils import schedule_coro
        from tahmeed.services.attachment_service import cleanup_attachment_orphans

        schedule_coro(cleanup_attachment_orphans(max_age_hours=24.0))

        def on_logout():
            asyncio.ensure_future(_do_logout(win))

        async def _do_logout(w: MainWindow):
            # Same save/discard prompt as window close — don't return to login
            # until the cashier has dealt with unsaved register rows.
            # After a live DB restore tokens are already cleared; skip the
            # unsaved prompt (pre-restore drafts are obsolete) and return
            # straight to login.
            if api_client.is_authenticated and not await w.prepare_to_leave():
                return
            try:
                await api_client.logout()
            except Exception:
                # Local logout must still complete if the server is unavailable.
                pass
            connectivity_monitor.stop()
            _return_to_login(login, w, _open_windows)

        win.logout_requested.connect(on_logout)
        loading.set_status("Almost ready…")
        loading.finish(win)
        # Check again once the dashboard is up so a release published since
        # launch shows as an in-app notification, not only at next sign-in.
        QTimer.singleShot(5_000, update_controller.check_now)

    login.login_successful.connect(on_login_success)

    def _reveal_login() -> None:
        # Must run after the qasync loop is running; LoginWindow.showEvent
        # schedules async work (first-run check) that needs an active loop.
        # Use QTimer (not an asyncio Task) so showEvent is not nested inside
        # another Task — Python 3.14 forbids that nesting.
        splash.finish(login)

    with loop:
        QTimer.singleShot(0, _reveal_login)
        loop.run_forever()
        # Clean up the API client while the loop is still open (exiting the
        # `with` block closes the loop, so this must run inside it).
        from tahmeed.services.connectivity_service import connectivity_monitor

        connectivity_monitor.stop()
        loop.run_until_complete(close_api())

    installer = pending_installer[0] if pending_installer else install_on_exit_path()
    app_lock.unlock()
    # Retain the Win32 mutex until this point so Inno cannot start while the
    # process still owns application resources.
    _release_windows_app_mutex(windows_mutex)
    if installer is not None:
        _launch_verified_installer(installer)


if __name__ == "__main__":
    main()
