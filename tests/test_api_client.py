import asyncio

import httpx

from tahmeed.services.api_client import (
    ApiAuthenticationError,
    ApiClient,
    ApiConnectionError,
)


def test_login_stores_tokens_and_authorizes_requests() -> None:
    async def scenario() -> None:
        seen_authorization = None

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal seen_authorization
            if request.url.path == "/v1/auth/login":
                return httpx.Response(
                    200,
                    json={"access_token": "access", "refresh_token": "refresh"},
                )
            seen_authorization = request.headers.get("authorization")
            return httpx.Response(200, json={"ok": True})

        client = ApiClient("https://api.test", transport=httpx.MockTransport(handler))
        await client.login("alice", "password")
        assert await client.request("GET", "v1/example") == {"ok": True}
        assert seen_authorization == "Bearer access"
        await client.close()

    asyncio.run(scenario())


def test_401_refreshes_once_and_retries_request() -> None:
    async def scenario() -> None:
        refreshes = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal refreshes
            if request.url.path == "/v1/auth/refresh":
                refreshes += 1
                return httpx.Response(
                    200,
                    json={"access_token": "new", "refresh_token": "rotated"},
                )
            if request.headers.get("authorization") == "Bearer old":
                return httpx.Response(401, json={"error": {"message": "expired"}})
            return httpx.Response(200, json={"ok": True})

        client = ApiClient("https://api.test", transport=httpx.MockTransport(handler))
        client.set_tokens({"access_token": "old", "refresh_token": "refresh"})
        results = await asyncio.gather(
            client.request("GET", "v1/a"),
            client.request("GET", "v1/b"),
        )
        assert results == [{"ok": True}, {"ok": True}]
        assert refreshes == 1
        await client.close()

    asyncio.run(scenario())


def test_failed_refresh_clears_session_and_normalizes_error() -> None:
    async def scenario() -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/auth/refresh":
                return httpx.Response(401, json={"error": {"message": "expired"}})
            return httpx.Response(
                401,
                json={
                    "error": {
                        "code": "invalid_token",
                        "message": "Access denied",
                        "request_id": "request-1",
                    }
                },
            )

        client = ApiClient("https://api.test", transport=httpx.MockTransport(handler))
        client.set_tokens({"access_token": "old", "refresh_token": "refresh"})
        try:
            await client.request("GET", "v1/private")
            raise AssertionError("request should fail")
        except ApiAuthenticationError as exc:
            assert exc.code == "invalid_token"
            assert exc.request_id == "request-1"
        assert not client.is_authenticated
        await client.close()

    asyncio.run(scenario())


def test_transport_errors_are_normalized(monkeypatch) -> None:
    _no_retry_delay(monkeypatch)

    async def scenario() -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("offline", request=request)

        client = ApiClient("https://api.test", transport=httpx.MockTransport(handler))
        client.set_tokens({"access_token": "access", "refresh_token": "refresh"})
        try:
            await client.request("GET", "v1/private")
            raise AssertionError("request should fail")
        except ApiConnectionError as exc:
            assert exc.code == "connection_error"
        await client.close()

    asyncio.run(scenario())


def test_transport_errors_feed_connectivity_monitor(monkeypatch) -> None:
    from tahmeed.services import connectivity_service as cs

    reported: list[str] = []

    class _Mon:
        def report_transport_failure(self, *, detail: str = "connection_error") -> None:
            reported.append(detail)

    monkeypatch.setattr(cs, "connectivity_monitor", _Mon())
    _no_retry_delay(monkeypatch)

    async def scenario() -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("offline", request=request)

        client = ApiClient("https://api.test", transport=httpx.MockTransport(handler))
        client.set_tokens({"access_token": "access", "refresh_token": "refresh"})
        try:
            await client.request("GET", "v1/private")
            raise AssertionError("request should fail")
        except ApiConnectionError:
            pass
        await client.close()

    asyncio.run(scenario())
    assert reported == ["connection_error"]


def test_health_probe_failures_do_not_echo_into_monitor(monkeypatch) -> None:
    from tahmeed.services import connectivity_service as cs

    reported: list[str] = []

    class _Mon:
        def report_transport_failure(self, *, detail: str = "connection_error") -> None:
            reported.append(detail)

    monkeypatch.setattr(cs, "connectivity_monitor", _Mon())
    _no_retry_delay(monkeypatch)

    async def scenario() -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("offline", request=request)

        client = ApiClient("https://api.test", transport=httpx.MockTransport(handler))
        try:
            await client.request("GET", "health/live", auth=False)
            raise AssertionError("request should fail")
        except ApiConnectionError:
            pass
        await client.close()

    asyncio.run(scenario())
    assert reported == []


def test_request_bytes_returns_raw_body() -> None:
    async def scenario() -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.headers.get("authorization") == "Bearer access"
            return httpx.Response(
                200,
                content=b"%PDF-binary",
                headers={"content-type": "application/octet-stream"},
            )

        client = ApiClient("https://api.test", transport=httpx.MockTransport(handler))
        client.set_tokens({"access_token": "access", "refresh_token": "refresh"})
        body = await client.request_bytes("GET", "v1/transactions/x/attachments/y/file")
        assert body == b"%PDF-binary"
        await client.close()

    asyncio.run(scenario())


def test_idle_connections_outlive_the_connectivity_probe_interval() -> None:
    from tahmeed.services.connectivity_service import ConnectivityMonitor

    async def scenario() -> None:
        client = ApiClient("https://api.test")
        pool = client._http()._transport._pool
        assert pool._keepalive_expiry * 1000 > ConnectivityMonitor.INTERVAL_MS
        assert pool._max_connections == 100
        assert pool._max_keepalive_connections == 20
        await client.close()

    asyncio.run(scenario())


def _no_retry_delay(monkeypatch) -> None:
    monkeypatch.setattr(ApiClient, "RETRY_DELAYS", (0.0, 0.0))


def test_stale_keepalive_read_error_is_retried_for_get(monkeypatch) -> None:
    """A pooled socket closed while idle fails with ReadError on reuse."""
    _no_retry_delay(monkeypatch)
    calls = 0

    async def scenario() -> None:
        nonlocal calls

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise httpx.ReadError("", request=request)
            return httpx.Response(200, json={"ok": True})

        client = ApiClient("https://api.test", transport=httpx.MockTransport(handler))
        client.set_tokens({"access_token": "access", "refresh_token": "refresh"})
        assert await client.request("GET", "v1/maps") == {"ok": True}
        await client.close()

    asyncio.run(scenario())
    assert calls == 2


def test_read_error_is_not_resent_for_post(monkeypatch) -> None:
    """The server may already have applied a POST; do not send it twice."""
    _no_retry_delay(monkeypatch)
    calls = 0

    async def scenario() -> None:
        nonlocal calls

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            raise httpx.ReadError("", request=request)

        client = ApiClient("https://api.test", transport=httpx.MockTransport(handler))
        client.set_tokens({"access_token": "access", "refresh_token": "refresh"})
        try:
            await client.request("POST", "v1/things", json={})
            raise AssertionError("request should fail")
        except ApiConnectionError:
            pass
        await client.close()

    asyncio.run(scenario())
    assert calls == 1


def test_connect_error_is_retried_for_post(monkeypatch) -> None:
    """A connect failure means nothing was sent, so any method may retry."""
    _no_retry_delay(monkeypatch)
    calls = 0

    async def scenario() -> None:
        nonlocal calls

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls < 3:
                raise httpx.ConnectError("blip", request=request)
            return httpx.Response(201, json={"id": 1})

        client = ApiClient("https://api.test", transport=httpx.MockTransport(handler))
        client.set_tokens({"access_token": "access", "refresh_token": "refresh"})
        assert await client.request("POST", "v1/things", json={}) == {"id": 1}
        await client.close()

    asyncio.run(scenario())
    assert calls == 3


def test_successful_call_reports_success_to_monitor(monkeypatch) -> None:
    from tahmeed.services import connectivity_service as cs

    successes: list[bool] = []

    class _Mon:
        def report_transport_failure(self, *, detail: str = "connection_error") -> None:
            pass

        def report_transport_success(self) -> None:
            successes.append(True)

    monkeypatch.setattr(cs, "connectivity_monitor", _Mon())

    async def scenario() -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, json={"error": {"message": "nope"}})

        client = ApiClient("https://api.test", transport=httpx.MockTransport(handler))
        client.set_tokens({"access_token": "access", "refresh_token": "refresh"})
        try:
            await client.request("GET", "v1/missing")
        except Exception:
            pass
        await client.close()

    asyncio.run(scenario())
    assert successes == [True]


def test_only_stdlib_encodings_are_advertised() -> None:
    """Never ask for zstd / br: a half-bundled zstandard in the frozen app made
    httpx crash on every compressed reply and sign-in hung (4.8.12)."""
    seen: list[str] = []

    async def scenario() -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.headers.get("accept-encoding", ""))
            return httpx.Response(200, json={"ok": True})

        client = ApiClient("https://api.test", transport=httpx.MockTransport(handler))
        await client.request("GET", "health/live", auth=False)
        await client.close()

    asyncio.run(scenario())
    assert seen == ["gzip, deflate"]


def test_read_only_post_duplicate_check_is_retried(monkeypatch) -> None:
    """Rescan in Possible duplicates: a stale socket must not fail the scan."""
    _no_retry_delay(monkeypatch)
    calls = 0

    async def scenario() -> None:
        nonlocal calls

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise httpx.ReadError("", request=request)
            return httpx.Response(200, json={"results": []})

        client = ApiClient("https://api.test", transport=httpx.MockTransport(handler))
        client.set_tokens({"access_token": "access", "refresh_token": "refresh"})
        assert await client.request(
            "POST", "v1/transactions/check-duplicates/bulk", json={}
        ) == {"results": []}
        await client.close()

    asyncio.run(scenario())
    assert calls == 2
