"""Shared asynchronous HTTP client for the desktop application's API domains."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from tahmeed.config import API_BASE_URL
from tahmeed.services.device_id import primary_mac_address


def _ensure_ssl_certs() -> None:
    """Point OpenSSL at certifi when frozen (common PyInstaller SSL failure)."""
    try:
        import os

        import certifi

        cacert = certifi.where()
        os.environ.setdefault("SSL_CERT_FILE", cacert)
        os.environ.setdefault("REQUESTS_CA_BUNDLE", cacert)
    except Exception:
        pass


_ensure_ssl_certs()


class ApiError(RuntimeError):
    """A normalized error returned by the Tahmeed API."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str = "api_error",
        details: Any = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.details = details
        self.request_id = request_id


class ApiConnectionError(ApiError):
    pass


class ApiAuthenticationError(ApiError):
    pass


class ApiClient:
    def __init__(
        self,
        base_url: str = API_BASE_URL,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/") + "/"
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._access_token: str | None = None
        self._refresh_token: str | None = None
        self._refresh_lock = asyncio.Lock()

    @property
    def is_authenticated(self) -> bool:
        return bool(self._access_token and self._refresh_token)

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            verify: Any = True
            try:
                import certifi

                verify = certifi.where()
            except Exception:
                verify = True
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=httpx.Timeout(15.0, connect=5.0),
                # Must outlive the 8s connectivity probe interval so probes
                # reuse the TLS connection instead of a fresh ~2s handshake.
                limits=httpx.Limits(
                    max_connections=100,
                    max_keepalive_connections=20,
                    keepalive_expiry=60.0,
                ),
                transport=self._transport,
                headers={
                    "Accept": "application/json",
                    # Only encodings the stdlib decodes. httpx otherwise
                    # advertises zstd / br whenever ``zstandard`` / ``brotli``
                    # merely import — a half-bundled zstandard in a frozen
                    # build then crashed every reply (sign-in hung in 4.8.12).
                    "Accept-Encoding": "gzip, deflate",
                },
                verify=verify,
            )
        return self._client

    def set_tokens(self, payload: dict[str, Any]) -> None:
        self._access_token = payload["access_token"]
        self._refresh_token = payload["refresh_token"]

    def clear_tokens(self) -> None:
        self._access_token = None
        self._refresh_token = None

    async def login(self, username: str, password: str) -> dict[str, Any]:
        self.clear_tokens()
        payload = await self.request(
            "POST",
            "v1/auth/login",
            auth=False,
            json={"username": username, "password": password},
        )
        self.set_tokens(payload)
        return payload

    async def _refresh(self, rejected_token: str | None) -> bool:
        async with self._refresh_lock:
            if self._access_token and self._access_token != rejected_token:
                return True
            token = self._refresh_token
            if not token:
                return False
            try:
                response = await self._http().post(
                    "v1/auth/refresh",
                    json={"refresh_token": token},
                    headers={"X-Device-Mac": primary_mac_address()},
                )
                if response.status_code >= 400:
                    self.clear_tokens()
                    return False
                self.set_tokens(response.json())
                return True
            except (httpx.HTTPError, ValueError, KeyError):
                self.clear_tokens()
                return False

    @staticmethod
    def _error(response: httpx.Response) -> ApiError:
        message = f"API request failed with status {response.status_code}"
        code = "http_error"
        details = None
        request_id = response.headers.get("x-request-id")
        try:
            body = response.json()
            data = body.get("error", body) if isinstance(body, dict) else {}
            if isinstance(data, dict):
                detail = data.get("detail")
                if isinstance(detail, list) and detail:
                    # FastAPI validation errors: [{loc, msg, type}, ...]
                    first = detail[0] if isinstance(detail[0], dict) else {}
                    detail_msg = str(
                        first.get("msg") or first.get("message") or detail[0]
                    )
                elif detail is not None:
                    detail_msg = str(detail)
                else:
                    detail_msg = ""
                message = str(
                    data.get("message") or detail_msg or message
                )
                code = str(data.get("code") or code)
                details = data.get("details", detail)
                request_id = data.get("request_id") or request_id
        except ValueError:
            if response.text.strip():
                message = response.text.strip()[:500]
        error_type = ApiAuthenticationError if response.status_code == 401 else ApiError
        return error_type(
            message,
            status_code=response.status_code,
            code=code,
            details=details,
            request_id=request_id,
        )

    async def _send(
        self,
        method: str,
        path: str,
        *,
        auth: bool = True,
        **kwargs: Any,
    ) -> httpx.Response:
        rejected_token = self._access_token
        headers = dict(kwargs.pop("headers", {}))
        headers.setdefault("X-Device-Mac", primary_mac_address())
        if auth:
            if not rejected_token:
                raise ApiAuthenticationError(
                    "You are not signed in.", status_code=401, code="not_authenticated"
                )
            headers["Authorization"] = f"Bearer {rejected_token}"
        response = await self._request_with_retry(method, path, headers, kwargs)

        if auth and response.status_code == 401 and await self._refresh(rejected_token):
            headers["Authorization"] = f"Bearer {self._access_token}"
            response = await self._request_with_retry(method, path, headers, kwargs)

        if response.status_code >= 400:
            raise self._error(response)
        return response

    # Methods that are safe to resend when we cannot tell whether the server
    # saw the first attempt (HTTP idempotent methods).
    _IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})
    # The request never left this machine, so resending is safe for any method.
    _NOT_SENT_ERRORS: tuple[type[Exception], ...] = (
        httpx.ConnectError,
        httpx.ConnectTimeout,
        httpx.PoolTimeout,
    )
    # A pooled keep-alive socket that Cloudflare, the ISP or a NAT box closed
    # while idle fails like this on reuse ("ReadError", "Server disconnected
    # without sending a response"). A fresh connection almost always works.
    _STALE_CONNECTION_ERRORS: tuple[type[Exception], ...] = (
        httpx.ReadError,
        httpx.WriteError,
        httpx.RemoteProtocolError,
    )
    # POST only because the query is too big for a URL: these change nothing
    # on the server, so a dropped socket can be resent like a GET. Without
    # this, Rescan in Possible duplicates failed with "ReadError" whenever the
    # pooled connection had gone stale while the dialog sat open.
    _READ_ONLY_POST_PATHS = frozenset({
        "v1/transactions/check-duplicates",
        "v1/transactions/check-duplicates/bulk",
        "v1/accountant/reports/categories/usage-totals",
        "v1/accountant/reports/payees/usage-totals",
        "v1/feeds/zambia-parking/sheet-exists",
        "v1/feeds/zambia-parking/existing-sheet-labels",
        "v1/feeds/zambia-parking/content-hash-matches",
    })
    # Pauses before attempt 2 and 3 (seconds).
    RETRY_DELAYS: tuple[float, ...] = (0.25, 0.75)

    def _is_retry_safe(self, method: str, path: str) -> bool:
        method = method.upper()
        if method in self._IDEMPOTENT_METHODS:
            return True
        return (
            method == "POST"
            and (path or "").strip("/").split("?", 1)[0] in self._READ_ONLY_POST_PATHS
        )

    def _can_retry(self, method: str, exc: Exception, path: str = "") -> bool:
        if isinstance(exc, self._NOT_SENT_ERRORS):
            return True
        if isinstance(exc, self._STALE_CONNECTION_ERRORS):
            return self._is_retry_safe(method, path)
        return False

    async def _request_with_retry(
        self,
        method: str,
        path: str,
        headers: dict[str, str],
        kwargs: dict[str, Any],
    ) -> httpx.Response:
        delays = self.RETRY_DELAYS
        attempt = 0
        while True:
            try:
                response = await self._http().request(
                    method, path, headers=headers, **kwargs
                )
            except httpx.RequestError as exc:
                if attempt < len(delays) and self._can_retry(method, exc, path):
                    await asyncio.sleep(delays[attempt])
                    attempt += 1
                    continue
                if isinstance(exc, httpx.TimeoutException):
                    err = ApiConnectionError(
                        f"The API request timed out ({self._base_url}).",
                        code="timeout",
                    )
                else:
                    detail = str(exc).strip() or type(exc).__name__
                    err = ApiConnectionError(
                        f"Unable to connect to the Tahmeed API "
                        f"({self._base_url.rstrip('/')}). {detail}",
                        code="connection_error",
                    )
                self._report_connectivity_failure(path, err)
                raise err from exc
            self._report_connectivity_success(path)
            return response

    async def request_response(
        self,
        method: str,
        path: str,
        *,
        auth: bool = True,
        **kwargs: Any,
    ) -> httpx.Response:
        """Like ``request``, but the caller needs the status and headers (304)."""
        return await self._send(method, path, auth=auth, **kwargs)

    async def request(
        self,
        method: str,
        path: str,
        *,
        auth: bool = True,
        **kwargs: Any,
    ) -> Any:
        response = await self._send(method, path, auth=auth, **kwargs)
        if response.status_code == 204 or not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise ApiError(
                "The API returned an invalid response.",
                status_code=response.status_code,
                code="invalid_response",
            ) from exc

    async def request_bytes(
        self,
        method: str,
        path: str,
        *,
        auth: bool = True,
        **kwargs: Any,
    ) -> bytes:
        """Authenticated request returning raw body (attachments / downloads)."""
        # Attachments can be large; allow a longer read timeout when caller omits one.
        kwargs.setdefault("timeout", httpx.Timeout(120.0, connect=5.0))
        response = await self._send(method, path, auth=auth, **kwargs)
        return response.content

    async def logout(self) -> None:
        try:
            if self._access_token:
                await self.request("POST", "v1/auth/logout")
        finally:
            self.clear_tokens()

    async def close(self) -> None:
        self.clear_tokens()
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    @staticmethod
    def _report_connectivity_failure(path: str, err: ApiConnectionError) -> None:
        """Layer 3 — feed transport failures into the connectivity banner.

        Health probes update the monitor themselves; echoing them would race.
        """
        try:
            from tahmeed.services.connectivity_service import (
                connectivity_monitor,
                is_health_probe_path,
            )

            if is_health_probe_path(path):
                return
            connectivity_monitor.report_transport_failure(
                detail=err.code or "connection_error"
            )
        except Exception:
            pass

    @staticmethod
    def _report_connectivity_success(path: str) -> None:
        """Any answer from the server (even a 4xx) proves the API is reachable.

        Clears a stale red banner as soon as a real call gets through, instead
        of waiting for the next probe tick.
        """
        try:
            from tahmeed.services.connectivity_service import (
                connectivity_monitor,
                is_health_probe_path,
            )

            if is_health_probe_path(path):
                return
            report = getattr(connectivity_monitor, "report_transport_success", None)
            if report is not None:
                report()
        except Exception:
            pass


api_client = ApiClient()


async def close_api() -> None:
    await api_client.close()
