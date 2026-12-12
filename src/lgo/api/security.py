"""Dashboard hardening: Host validation, CSRF, security headers (CSP)."""

from __future__ import annotations

import secrets
from collections.abc import Awaitable, Callable

from fastapi import HTTPException, Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import PlainTextResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_FORM_BODY = 256 * 1024
MAX_UPLOAD_BODY = 51 * 1024 * 1024  # a 50 MB video plus form fields


class _BodyTooLargeError(HTTPException):
    def __init__(self) -> None:
        super().__init__(status_code=413, detail="request too large")


CSRF_COOKIE = "lgo_csrf"
CSRF_FIELD = "csrf_token"
CSRF_HEADER = "x-csrf-token"

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; font-src 'self'; object-src 'none'; frame-ancestors 'none'; "
    "base-uri 'none'; form-action 'self'"
)

SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    # same-origin, not no-referrer: with no-referrer, Chromium sends "Origin: null" on form
    # POSTs, which the Origin check below (correctly) rejects.
    "Referrer-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "no-store",
}


def allowed_hosts(port: int) -> frozenset[str]:
    return frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})


def allowed_origins(port: int) -> frozenset[str]:
    return frozenset({f"http://127.0.0.1:{port}", f"http://localhost:{port}"})


class HostAndHeadersMiddleware(BaseHTTPMiddleware):
    """Rejects unexpected Host headers (DNS rebinding) and adds security headers."""

    def __init__(
        self, app: ASGIApp, port: int, *, extra_hosts: frozenset[str] = frozenset()
    ) -> None:
        super().__init__(app)
        self._hosts = allowed_hosts(port) | extra_hosts

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        host = request.headers.get("host", "")
        if host not in self._hosts:
            response: Response = PlainTextResponse("invalid host header", status_code=400)
        else:
            response = await call_next(request)
        for key, value in SECURITY_HEADERS.items():
            response.headers.setdefault(key, value)
        return response


class BodyLimitMiddleware:
    """Stops reading a request body past the limit, before it is parsed or written to disk."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        upload = path.startswith("/creative/") and path.endswith("/upload")
        limit = MAX_UPLOAD_BODY if upload else MAX_FORM_BODY
        declared = dict(scope["headers"]).get(b"content-length", b"")
        too_large = PlainTextResponse("request too large", status_code=413)
        if declared.isdigit() and int(declared) > limit:
            await too_large(scope, receive, send)
            return
        seen = 0
        started = False

        async def limited() -> Message:
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    raise _BodyTooLargeError
            return message

        async def tracked(message: Message) -> None:
            nonlocal started
            started = True
            await send(message)

        try:
            await self.app(scope, limited, tracked)
        except _BodyTooLargeError:
            if not started:
                await too_large(scope, receive, send)


def csrf_token_for(request: Request) -> str:
    """Reuse the browser's token, or mint a new one."""
    token = request.cookies.get(CSRF_COOKIE)
    if not token or len(token) < 32:
        token = secrets.token_urlsafe(32)
    return token


def set_csrf_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        CSRF_COOKIE, token, httponly=True, samesite="strict", secure=False, path="/"
    )


async def verify_csrf(
    request: Request, port: int, *, extra_origins: frozenset[str] = frozenset()
) -> None:
    """Double-submit check plus Origin check. Raises 403 on any mismatch."""
    origin = request.headers.get("origin")
    if origin is not None and origin not in (allowed_origins(port) | extra_origins):
        raise HTTPException(status_code=403, detail="cross-origin request rejected")

    cookie = request.cookies.get(CSRF_COOKIE)
    sent = request.headers.get(CSRF_HEADER)
    if sent is None:
        form = await request.form()
        value = form.get(CSRF_FIELD)
        sent = value if isinstance(value, str) else None
    if not cookie or not sent or not secrets.compare_digest(cookie, sent):
        raise HTTPException(status_code=403, detail="missing or invalid CSRF token")
