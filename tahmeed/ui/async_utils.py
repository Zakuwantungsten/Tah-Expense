"""Helpers for scheduling asyncio work from Qt UI code (Python 3.14-safe)."""

from __future__ import annotations

import asyncio
import sys
from contextlib import contextmanager
from typing import Any, Callable, Coroutine, Iterator, Optional

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget


# Pause before a task step that hit a nested Qt loop is tried again (seconds).
_NESTED_STEP_RETRY_S = 0.02


class _NestingSafeHandle(asyncio.Handle):
    """A loop callback that will not step a Task inside another Task's step.

    A modal ``exec()``, ``QMessageBox`` or ``processEvents`` called from inside
    a coroutine runs a nested Qt loop while that Task is still current. qasync
    keeps firing callbacks there, and Python 3.12+ refuses to step a second
    Task (``RuntimeError: Cannot enter into task … while another task … is
    being executed``). That wakeup is then lost: an in-flight HTTP read or
    connect fails as ``ReadError`` and the app shows "Cannot reach the
    Tahmeed API" while the network is fine.

    Here the step waits on a short timer until the outer Task yields (the
    dialog closes), then runs normally.
    """

    __slots__ = ()

    def _run(self) -> None:
        owner = getattr(self._callback, "__self__", None)
        if isinstance(owner, asyncio.Task):
            loop = self._loop
            try:
                current = asyncio.current_task(loop)
            except RuntimeError:
                current = None
            if current is not None and current is not owner:
                # Same handle object: a later cancel() still applies.
                loop._add_callback(self, _NESTED_STEP_RETRY_S)
                return
        super()._run()


def make_event_loop(app: Any) -> asyncio.AbstractEventLoop:
    """qasync loop whose Task steps never collide inside nested Qt loops."""
    import qasync

    class NestingSafeQEventLoop(qasync.QEventLoop):
        def _add_callback(self, handle, delay=0):  # noqa: D401 - qasync hook
            if type(handle) is asyncio.Handle:
                handle.__class__ = _NestingSafeHandle
            return super()._add_callback(handle, delay)

    return NestingSafeQEventLoop(app)


def in_running_task() -> bool:
    try:
        return asyncio.current_task() is not None
    except RuntimeError:
        return False


def safe_process_events() -> None:
    """``QApplication.processEvents`` only when no asyncio Task is current."""
    if in_running_task():
        return
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    if app is not None:
        app.processEvents()


def schedule_call(fn: Callable[[], Any]) -> None:
    """Run *fn* now, or on the next Qt tick if an asyncio Task is current.

    If *fn* returns a coroutine / awaitable, schedule it on the asyncio loop
    (avoids ``RuntimeWarning: coroutine was never awaited``).
    """

    def _run() -> None:
        result = fn()
        if asyncio.iscoroutine(result) or isinstance(result, asyncio.Future):
            schedule_coro(result)  # type: ignore[arg-type]
            return
        # async def methods bound as ``widget.refresh`` return a coroutine.
        if hasattr(result, "__await__"):
            schedule_coro(result)  # type: ignore[arg-type]

    if in_running_task():
        QTimer.singleShot(0, _run)
    else:
        _run()


def create_task(coro: Coroutine[Any, Any, Any]) -> asyncio.Task:
    """Create a Task without eager-start (safe to call from inside another Task).

    Python 3.14 + Qt ``processEvents`` will otherwise try to enter the new task
    while the parent is still current and raise RuntimeError.
    """
    loop = asyncio.get_running_loop()
    if sys.version_info >= (3, 12):
        try:
            return loop.create_task(coro, eager_start=False)
        except TypeError:
            pass
    return loop.create_task(coro)


def schedule_coro(coro: Coroutine[Any, Any, Any]) -> None:
    """Schedule *coro* on the running asyncio loop without nesting into a task.

    Python 3.14 raises ``RuntimeError: Cannot enter into task ... while another
    task ... is being executed`` when a new Task is started (or stepped via
    ``QApplication.processEvents``) while another Task is current. Deferring to
    the next Qt tick exits the current Task before the new one runs.
    """

    def _kick() -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            coro.close()
            return
        # Timer may fire while still inside another task's nested Qt loop
        # (QMessageBox / QFileDialog). Defer again instead of colliding.
        if in_running_task():
            QTimer.singleShot(50, _kick)
            return
        create_task(coro)

    if in_running_task():
        QTimer.singleShot(0, _kick)
    else:
        _kick()


async def await_blocking(fn: Callable[[], Any]) -> Any:
    """Run a blocking Qt modal (``QMessageBox``, file dialog) without nesting tasks.

    Modal ``exec()`` pumps Qt events while the caller Task is still marked
    current. Background Futures (notification long-poll, connectivity) then
    wake via ``task_wakeup`` and Python 3.14 raises ``Cannot enter into task``.

    ``qasync.asyncWrap`` schedules *fn* on a Qt timer so the modal runs with
    no asyncio Task current — safe under 3.14. Outside a running loop, *fn*
    runs inline.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return fn()
    from qasync import asyncWrap

    return await asyncWrap(fn)


def find_poll_pausable(widget: Optional[QWidget]) -> Optional[Any]:
    """Walk parents for an object with ``pause_notification_polling``."""
    w = widget
    while w is not None:
        if hasattr(w, "pause_notification_polling") and hasattr(
            w, "resume_notification_polling"
        ):
            return w
        w = w.parent() if hasattr(w, "parent") else None
    return None


# Nested Qt loops (import gate, export save dialogs, QMessageBox) must not
# resume background polls until the outermost caller finishes.
_poll_pause_depth = 0


@contextmanager
def pause_background_polls(widget: Optional[QWidget]) -> Iterator[None]:
    """Pause badge / connectivity polls during nested Qt event loops.

    Modal dialogs (QFileDialog, QMessageBox, progress) pump Qt events while an
    asyncio Task is still current. In-flight connectivity and notification
    tasks then wake via ``task_wakeup`` and Python 3.14 raises
    ``Cannot enter into task … while another task … is being executed``.

    Always pause the process-wide connectivity monitor. Also pause accountant
    notification polling when *widget* sits under AccountantDashboard.

    Re-entrant: only the outermost caller resumes polling.
    """
    global _poll_pause_depth
    dash = find_poll_pausable(widget)
    from tahmeed.services.connectivity_service import connectivity_monitor

    if _poll_pause_depth == 0:
        if dash is not None:
            dash.pause_notification_polling()
        else:
            connectivity_monitor.pause()
    _poll_pause_depth += 1
    try:
        yield
    finally:
        _poll_pause_depth = max(0, _poll_pause_depth - 1)
        if _poll_pause_depth == 0:
            if dash is not None:
                dash.resume_notification_polling()
            else:
                connectivity_monitor.resume()
