"""Upper bounds for request bodies, enforced before anything parses them.

Login and invite forms can be posted without an account, so they get a small
limit. Everything else may be as large as one image upload.
"""

from __future__ import annotations

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.common import UPLOAD_OVERHEAD
from app.editor import MAX_ASSET_BYTES

PUBLIC_FORM_BYTES = 64 * 1024
MAX_BODY_BYTES = MAX_ASSET_BYTES + UPLOAD_OVERHEAD


def body_limit(path: str) -> int:
    public = path == "/login" or path.startswith("/invite/")
    return PUBLIC_FORM_BYTES if public else MAX_BODY_BYTES


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return
        limit = body_limit(scope["path"])
        too_large = JSONResponse({"error": "too_large"}, status_code=413)
        length = dict(scope["headers"]).get(b"content-length", b"")
        if length.isdigit() and int(length) > limit:
            await too_large(scope, receive, send)
            return
        # Read the body here: a chunked request announces no length.
        messages: list[Message] = []
        size = 0
        while True:
            message = await receive()
            messages.append(message)
            size += len(message.get("body", b""))
            if size > limit:
                await too_large(scope, receive, send)
                return
            if message["type"] != "http.request" or not message.get("more_body", False):
                break

        async def replay() -> Message:
            return messages.pop(0) if messages else await receive()

        await self.app(scope, replay, send)
