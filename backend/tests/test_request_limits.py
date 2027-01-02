import asyncio

from app.request_limits import RequestBodyLimitMiddleware


def _run_middleware(headers, messages, limit=8, path="/test", route_limits=None):
    received_messages = list(messages)
    sent = []
    downstream_calls = []

    async def receive():
        if received_messages:
            return received_messages.pop(0)
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    async def app(scope, inner_receive, inner_send):
        downstream_calls.append(True)
        while True:
            message = await inner_receive()
            if message.get("type") == "http.request" and not message.get("more_body", False):
                break
        await inner_send({
            "type": "http.response.start",
            "status": 200,
            "headers": [],
        })
        await inner_send({"type": "http.response.body", "body": b"ok"})

    middleware = RequestBodyLimitMiddleware(app, max_body_bytes=limit, route_limits=route_limits)
    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "headers": headers,
    }
    asyncio.run(middleware(scope, receive, send))
    return sent, downstream_calls


def test_request_body_limit_rejects_oversized_content_length_before_route():
    sent, downstream_calls = _run_middleware(
        [(b"content-length", b"9")],
        [],
        limit=8,
    )
    assert sent[0]["status"] == 413
    assert downstream_calls == []


def test_request_body_limit_rejects_chunked_body_over_budget():
    sent, downstream_calls = _run_middleware(
        [],
        [
            {"type": "http.request", "body": b"12345", "more_body": True},
            {"type": "http.request", "body": b"67890", "more_body": False},
        ],
        limit=8,
    )
    assert sent[0]["status"] == 413
    assert downstream_calls == [True]


def test_request_body_limit_allows_body_within_budget():
    sent, downstream_calls = _run_middleware(
        [(b"content-length", b"5")],
        [{"type": "http.request", "body": b"12345", "more_body": False}],
        limit=8,
    )
    assert sent[0]["status"] == 200
    assert downstream_calls == [True]


def test_request_body_limit_ignores_non_http_scopes():
    sent = []
    called = []

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        sent.append(message)

    async def app(scope, inner_receive, inner_send):
        called.append(scope["type"])

    middleware = RequestBodyLimitMiddleware(app, max_body_bytes=8)
    asyncio.run(middleware({"type": "websocket", "headers": []}, receive, send))
    assert called == ["websocket"]
    assert sent == []



def test_request_body_limit_supports_explicit_upload_route_budget():
    sent, _ = _run_middleware(
        [(b"content-length", b"10")],
        [{"type": "http.request", "body": b"0123456789", "more_body": False}],
        limit=8,
        path="/api/v1/files",
        route_limits={("POST", "/api/v1/files"): 12},
    )
    assert sent[0]["status"] == 200


def test_request_body_limit_still_rejects_upload_above_route_budget():
    sent, _ = _run_middleware(
        [(b"content-length", b"13")],
        [],
        limit=8,
        path="/api/v1/files",
        route_limits={("POST", "/api/v1/files"): 12},
    )
    assert sent[0]["status"] == 413


def test_request_body_limit_does_not_apply_upload_budget_to_other_routes():
    sent, _ = _run_middleware(
        [(b"content-length", b"10")],
        [],
        limit=8,
        path="/api/v1/chat",
        route_limits={("POST", "/api/v1/files"): 12},
    )
    assert sent[0]["status"] == 413


def test_request_body_limit_supports_wildcard_checkpoint_upload_route():
    sent, _ = _run_middleware(
        [(b"content-length", b"100")],
        [{"type": "http.request", "body": b"x" * 100, "more_body": False}],
        limit=8,
        path="/api/v1/images/admin/models/abc-123/upload",
        route_limits={("POST", "/api/v1/images/admin/models/*/upload"): 128},
    )
    assert sent[0]["status"] == 200


def test_request_body_limit_wildcard_does_not_apply_to_neighbouring_routes():
    sent, _ = _run_middleware(
        [(b"content-length", b"100")],
        [],
        limit=8,
        path="/api/v1/images/admin/models/abc-123/review",
        route_limits={("POST", "/api/v1/images/admin/models/*/upload"): 128},
    )
    assert sent[0]["status"] == 413
