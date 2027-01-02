from __future__ import annotations

from collections.abc import Awaitable, Callable
from fnmatch import fnmatchcase
from typing import Any


class RequestBodyTooLarge(Exception):
    """Raised when an incoming HTTP request exceeds its configured byte budget."""


class RequestBodyLimitMiddleware:
    """Pure ASGI middleware that bounds declared and streamed request bodies."""

    def __init__(
        self,
        app: Callable[..., Awaitable[None]],
        max_body_bytes: int = 32 * 1024 * 1024,
        route_limits: dict[tuple[str, str], int] | None = None,
    ):
        if max_body_bytes <= 0:
            raise ValueError("max_body_bytes must be positive")
        self.app = app
        self.max_body_bytes = max_body_bytes
        self.route_limits = {
            (method.upper(), path): limit
            for (method, path), limit in (route_limits or {}).items()
            if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0
        }

    async def __call__(self, scope: dict[str, Any], receive: Callable[..., Awaitable[dict[str, Any]]], send: Callable[..., Awaitable[None]]) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", ""))
        max_body_bytes = self.route_limits.get((method, path))
        if max_body_bytes is None:
            max_body_bytes = next(
                (limit for (route_method, pattern), limit in self.route_limits.items()
                 if route_method == method and "*" in pattern and fnmatchcase(path, pattern)),
                self.max_body_bytes,
            )

        headers = {
            key.lower(): value
            for key, value in scope.get("headers", [])
        }
        declared = headers.get(b"content-length")
        if declared is not None:
            try:
                declared_size = int(declared)
            except (TypeError, ValueError):
                declared_size = None
            if declared_size is not None and (declared_size < 0 or declared_size > max_body_bytes):
                await self._reject(send)
                return

        received = 0

        async def limited_receive() -> dict[str, Any]:
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body", b""))
                if received > max_body_bytes:
                    raise RequestBodyTooLarge
            return message

        try:
            await self.app(scope, limited_receive, send)
        except RequestBodyTooLarge:
            await self._reject(send)

    async def _reject(self, send: Callable[..., Awaitable[None]]) -> None:
        body = b'{"detail":"Request body too large"}'
        await send({
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        })
        await send({"type": "http.response.body", "body": body})
