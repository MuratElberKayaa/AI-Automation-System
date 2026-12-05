"""Güvenlik başlıkları ve API hız sınırlama (Rate Limiting) middleware'leri (FAZ 5.5)."""

from __future__ import annotations

import time
from collections import defaultdict, deque

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from app.config import settings


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """XSS, Clickjacking ve MIME sniffing saldırılarına karşı güvenlik başlıkları ekler."""

    async def dispatch(self, request: Request, call_next) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy", "geolocation=(), microphone=(), camera=()"
        )
        response.headers.setdefault(
            "Content-Security-Policy",
            (
                "default-src 'self'; "
                "script-src 'self' https://cdn.tailwindcss.com 'unsafe-inline'; "
                "style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; "
                "connect-src 'self'; "
                "frame-ancestors 'none'; "
                "base-uri 'self'"
            ),
        )
        return response


class RateLimitMiddleware(BaseHTTPMiddleware):
    """IP ve endpoint grubu bazlı kayan pencere (sliding-window) hız sınırlayıcı."""

    def __init__(self, app, window_seconds: int = 60) -> None:
        super().__init__(app)
        self.window_seconds = window_seconds
        self._buckets: dict[tuple[str, str], deque[float]] = defaultdict(deque)

    def reset(self) -> None:
        self._buckets.clear()

    def _classify_limit(self, path: str, method: str) -> tuple[str, int] | None:
        if not path.startswith("/api/"):
            return None
        if path == "/api/auth/login" and method == "POST":
            return ("auth_login", 10)
        if path in ("/api/companies/import-csv", "/api/campaigns/schedule"):
            return ("bulk_ops", 20)
        if path.endswith("/respond") and method == "POST":
            return ("manual_send", 30)
        return ("api_general", 120)

    async def dispatch(self, request: Request, call_next) -> Response:
        if not settings.rate_limit_enabled:
            return await call_next(request)

        bucket_rule = self._classify_limit(request.url.path, request.method.upper())
        if bucket_rule is None:
            return await call_next(request)

        group, limit = bucket_rule
        forwarded = request.headers.get("X-Forwarded-For")
        client_ip = (
            forwarded.split(",")[0].strip()
            if forwarded
            else (request.client.host if request.client else "unknown")
        )

        now = time.monotonic()
        key = (client_ip, group)
        entries = self._buckets[key]
        cutoff = now - self.window_seconds
        while entries and entries[0] < cutoff:
            entries.popleft()

        if len(entries) >= limit:
            return JSONResponse(
                status_code=429,
                content={
                    "detail": "Çok fazla istek gönderildi. Lütfen kısa süre sonra tekrar deneyin."
                },
                headers={"Retry-After": str(self.window_seconds)},
            )

        entries.append(now)
        return await call_next(request)
