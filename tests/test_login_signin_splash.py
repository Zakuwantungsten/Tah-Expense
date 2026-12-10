"""Sign In shows the brand splash for the whole wait, and recovers on failure."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from tahmeed.services.api_client import ApiError


@pytest.fixture
def login(monkeypatch):
    QApplication.instance() or QApplication([])
    from tahmeed.ui import login as mod

    monkeypatch.setattr(mod.LoginWindow, "_persist_remember", lambda self, u: None)
    win = mod.LoginWindow()
    win._username.setText("mkali")
    win._password.setText("secret")
    win.show()
    yield mod, win
    win._close_signin_splash()
    win.close()


def _run_login(mod, win, monkeypatch, authenticate):
    seen = {}

    async def fake_auth(username, password):
        # While the request is in flight the splash is up and the form hidden.
        seen["splash_visible"] = (
            win._signin_splash is not None and win._signin_splash.isVisible()
        )
        seen["form_hidden"] = not win.isVisible()
        seen["status"] = (
            win._signin_splash._status_base if win._signin_splash else None
        )
        return await authenticate()

    monkeypatch.setattr(mod, "authenticate", fake_auth)
    asyncio.run(win._do_login())
    return seen


def test_splash_covers_signin_and_is_handed_to_dashboard(login, monkeypatch):
    mod, win = login
    emitted = []
    win.login_successful.connect(emitted.append)
    user = SimpleNamespace(role="cashier")

    async def ok():
        return user

    seen = _run_login(mod, win, monkeypatch, ok)
    assert seen == {"splash_visible": True, "form_hidden": True, "status": "Signing in"}
    assert emitted == [user]
    splash = win.take_signin_splash()
    assert splash is not None and splash.isVisible()
    assert splash._status_base == "Signed in — loading"
    assert win.take_signin_splash() is None  # handed over exactly once
    splash.finish(None)


def test_wrong_password_closes_splash_and_restores_form(login, monkeypatch):
    mod, win = login

    async def bad():
        return None

    seen = _run_login(mod, win, monkeypatch, bad)
    assert seen["splash_visible"]
    assert win._signin_splash is None
    assert win.isVisible()
    assert win._login_error.text() == "Invalid username or password."
    assert win._login_btn.isEnabled()


def test_api_error_restores_form_with_message(login, monkeypatch):
    mod, win = login

    async def down():
        raise ApiError("Unable to connect to the Tahmeed API.")

    _run_login(mod, win, monkeypatch, down)
    assert win._signin_splash is None
    assert win.isVisible()
    assert "Unable to connect" in win._login_error.text()


def test_unexpected_error_never_leaves_signin_stuck(login, monkeypatch):
    mod, win = login

    async def boom():
        raise AttributeError("module 'zstandard' has no attribute 'ZstdDecompressor'")

    _run_login(mod, win, monkeypatch, boom)
    assert win._signin_splash is None
    assert win.isVisible()
    assert win._login_btn.isEnabled()
    assert win._login_btn.text().strip() == "Sign In"
    assert "unexpectedly" in win._login_error.text()
