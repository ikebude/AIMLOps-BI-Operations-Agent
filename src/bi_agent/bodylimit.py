"""Refuse request bodies that are larger than an endpoint could ever need.

A pure ASGI middleware, so it also counts bodies sent without a Content-Length header.
Dataset uploads (PUT /v1/workspaces/<id>/datasets/<name>) are left to their own 20 MB limit.
"""

from __future__ import annotations

import json
import re
from typing import Any, Awaitable, Callable, Dict

from fastapi import HTTPException

Scope = Dict[str, Any]
Message = Dict[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]

_UPLOAD_PATH = re.compile(r"^/v1/workspaces/[^/]+/datasets/[^/]+$")


class _TooLarge(HTTPException):
    """An HTTPException, so FastAPI's body parsing passes it on as a 413 instead of a 400."""

    def __init__(self) -> None:
        super().__init__(status_code=413, detail="Request body is too large.")


class BodySizeLimit:
    def __init__(self, app: Callable[..., Awaitable[None]], max_bytes: int = 1_000_000) -> None:
        self.app = app
        self.max_bytes = max_bytes

    def _exempt(self, scope: Scope) -> bool:
        return scope.get("method") == "PUT" and bool(_UPLOAD_PATH.match(scope.get("path", "")))

    async def _refuse(self, send: Send) -> None:
        body = json.dumps({"detail": "Request body is too large."}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self._exempt(scope):
            await self.app(scope, receive, send)
            return
        for key, value in scope.get("headers", []):
            if key == b"content-length":
                if not value.isdigit() or int(value) > self.max_bytes:
                    await self._refuse(send)
                    return
        received = 0
        started = False

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise _TooLarge()
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message.get("type") == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _TooLarge:
            if not started:
                await self._refuse(send)
