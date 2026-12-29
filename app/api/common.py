"""Shared helpers for HTML routes."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse
from starlette.datastructures import UploadFile

from app.auth import csrf_token_for


def render(request: Request, template: str, status_code: int = 200, **context: Any) -> HTMLResponse:
    """Render a template with the current identity and CSRF token in the context."""
    env = request.app.state.templates
    html = env.get_template(template).render(
        identity=getattr(request.state, "identity", None),
        csrf_token=csrf_token_for(request),
        **context,
    )
    return HTMLResponse(html, status_code=status_code)


def wants_html(request: Request) -> bool:
    return request.method in ("GET", "HEAD", "POST") and not request.url.path.startswith(
        ("/api/", "/events")
    )


UPLOAD_OVERHEAD = 64 * 1024  # multipart boundaries and part headers


class UploadRejected(Exception):
    def __init__(self, status_code: int, error: str) -> None:
        self.status_code = status_code
        self.error = error


@contextlib.asynccontextmanager
async def single_upload(request: Request, max_bytes: int) -> AsyncIterator[UploadFile]:
    """The multipart field ``file``; the request body is never read beyond the limit."""
    limit = max_bytes + UPLOAD_OVERHEAD
    length = request.headers.get("content-length")
    if length and (not length.isdigit() or int(length) > limit):
        raise UploadRejected(413, "too_large")
    received = 0
    receive = request.receive

    async def limited_receive():
        nonlocal received
        message = await receive()
        received += len(message.get("body", b""))
        if received > limit:
            raise UploadRejected(413, "too_large")
        return message

    try:
        form = await Request(request.scope, limited_receive).form(max_files=1, max_fields=1)
    except HTTPException as exc:
        raise UploadRejected(422, "invalid request") from exc
    try:
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise UploadRejected(422, "invalid request")
        yield upload
    finally:
        await form.close()
