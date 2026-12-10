"""Bounded, fail-closed HTTP controls for the hosted AutoClip API.

This process-level defense limits unexpected input before JSON decoding and
provider calls. It is intentionally *not* a substitute for an upstream WAF /
rate limiter across all replicas. Do not trust browser-controlled X-Forwarded-For.
"""

from __future__ import annotations

import hashlib
import math
import threading
import time
from collections import deque
from collections.abc import Callable

from starlette.responses import JSONResponse

# All server routes consume bounded JSON. File bytes go directly to Supabase
# through signed object tickets, not through the FastAPI request body.
MAX_JSON_BYTES = 256 * 1024
MAX_WEBHOOK_BYTES = 512 * 1024
# Two-hour podcast timelines can approach the validated 900 KB receipt ceiling.
MAX_RENDER_RECEIPT_BYTES = 1024 * 1024
WINDOW_SECONDS = 60.0
MAX_CLIENT_BUCKETS = 20_000

# Applied per bearer token (or to the remote address if unauthenticated).
# Lower values apply to operations that create spend or external side effects.
GROUP_LIMITS = {
    "checkout": 10,
    "portal": 10,
    "uploads": 15,
    "jobs": 24,
    "studio-render": 12,
    "thumbnail": 20,
    "integrations": 30,
    "invite": 12,
    "quote": 60,
    "music-plan": 4,
    "scan": 30,
    "webhook": 120,
    "oauth-callback": 60,
    "default-write": 120,
    "worker-receipt": 20,
    "cpu-worker": 90,
    "read": 300,
    "catalog": 180,
}


class FixedWindowLimiter:
    """Thread-safe bounded rolling-window limiter (best effort per API process)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._events: dict[tuple[str, str], deque[float]] = {}

    def clear(self):
        """For deterministic isolated tests; never called from live routes."""
        with self._lock:
            self._events.clear()

    def allow(self, identity: str, group: str, limit: int, now: float | None = None):
        if now is None:
            now = time.monotonic()
        key = (identity, group)
        with self._lock:
            if len(self._events) >= MAX_CLIENT_BUCKETS and key not in self._events:
                # Bounded memory even under unbounded random bearer tokens.
                self._events = {
                    k: v for k, v in self._events.items() if v and now - v[-1] < WINDOW_SECONDS
                }
                if len(self._events) >= MAX_CLIENT_BUCKETS:
                    return False, math.ceil(WINDOW_SECONDS)
            events = self._events.setdefault(key, deque())
            while events and events[0] <= now - WINDOW_SECONDS:
                events.popleft()
            if len(events) >= limit:
                return False, max(1, math.ceil(WINDOW_SECONDS - (now - events[0])))
            events.append(now)
            return True, 0


limiter = FixedWindowLimiter()


def route_group(method: str, path: str) -> str:
    if path.startswith("/internal/compute/"):
        return "worker-receipt" if path.endswith("/complete") else "cpu-worker"
    if path == "/v1/catalog":
        return "catalog"
    if path == "/v1/billing/webhook":
        return "webhook"
    if path == "/v1/integrations/oauth/callback":
        return "oauth-callback"
    if method in ("GET", "HEAD"):
        return "read"
    if path == "/v1/checkout":
        return "checkout"
    if path == "/v1/billing/portal":
        return "portal"
    if path == "/v1/uploads":
        return "uploads"
    if path == "/v1/jobs":
        return "jobs"
    if path == "/v1/referrals/invite":
        return "invite"
    if path.endswith("/music/plan"):
        return "music-plan"
    if path == "/v1/quote" or path.endswith("/quote"):
        return "quote"
    if path.endswith("/scan"):
        return "scan"
    if path.startswith("/v1/integrations/"):
        return "integrations"
    if "/thumbnail/" in path:
        return "thumbnail"
    if path.startswith("/v1/compute/devices/") and "/jobs/" in path and path.endswith("/complete"):
        return "worker-receipt"
    if path.startswith("/v1/studio/") and path.endswith("/render"):
        return "studio-render"
    return "default-write"


def key_for(headers: list[tuple[bytes, bytes]], client: str) -> str:
    """Never keep/log raw bearer tokens; avoid treating forged proxy headers as identity."""
    auth = next((v for k, v in headers if k.lower() == b"authorization"), b"")
    if auth.lower().startswith(b"bearer ") and len(auth) <= 8192:
        return "t:" + hashlib.sha256(auth).hexdigest()[:28]
    return "ip:" + client


class CloudSecurityMiddleware:
    def __init__(self, app: Callable):
        self.app = app

    async def __call__(self, scope: dict, receive: Callable, send: Callable):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        method = scope.get("method", "GET").upper()
        path = scope.get("path", "")
        client = str((scope.get("client") or ("unknown",))[0])
        headers = scope.get("headers", [])
        security_headers = [
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            (b"referrer-policy", b"no-referrer"),
            (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
        ]
        if path.startswith(("/v1/", "/internal/compute/")):
            security_headers.append((b"cache-control", b"no-store"))

        async def guarded_send(message: dict):
            if message["type"] == "http.response.start":
                message = {
                    **message,
                    "headers": list(message.get("headers", [])) + security_headers,
                }
            await send(message)

        async def fail(status: int, message: str, extra: dict | None = None):
            response = JSONResponse({"detail": message}, status_code=status, headers=extra)
            await response(scope, receive, guarded_send)

        if not path.startswith(("/v1/", "/internal/compute/")) or method == "OPTIONS":
            return await self.app(scope, receive, guarded_send)

        group = route_group(method, path)
        identity = key_for(headers, client)
        # A global per-source floor stops arbitrary bearer-token rotation from
        # defeating the per-token request limits. Avoid trusting X-Forwarded-For.
        ok, retry = limiter.allow("ip:" + client, "global", 600)
        if not ok:
            return await fail(
                429, "Too many API requests. Try again shortly.", {"Retry-After": str(retry)}
            )
        ok, retry = limiter.allow(identity, group, GROUP_LIMITS[group])
        if not ok:
            return await fail(
                429, "Request limit reached. Try again shortly.", {"Retry-After": str(retry)}
            )

        if method not in ("POST", "PUT", "PATCH", "DELETE"):
            return await self.app(scope, receive, guarded_send)

        bound = {"webhook": MAX_WEBHOOK_BYTES, "worker-receipt": MAX_RENDER_RECEIPT_BYTES}.get(
            group, MAX_JSON_BYTES
        )
        content_lengths = [v for k, v in headers if k.lower() == b"content-length"]
        if len(content_lengths) > 1:
            return await fail(400, "Ambiguous Content-Length header.")
        if content_lengths:
            try:
                stated = int(content_lengths[0])
            except ValueError:
                return await fail(400, "Invalid Content-Length header.")
            if stated < 0:
                return await fail(400, "Invalid Content-Length header.")
            if stated > bound:
                return await fail(413, "Request body is too large.")

        # Chunked/unknown-length requests need the SAME limit, without first
        # allocating an unbounded body using request.body().
        captured: list[dict] = []
        amount = 0
        while True:
            part = await receive()
            if part["type"] == "http.disconnect":
                return
            if part["type"] != "http.request":
                return await fail(400, "Invalid request body.")
            amount += len(part.get("body", b""))
            if amount > bound:
                return await fail(413, "Request body is too large.")
            captured.append(part)
            if not part.get("more_body"):
                break

        async def replay_receive():
            if captured:
                return captured.pop(0)
            return await receive()

        return await self.app(scope, replay_receive, guarded_send)
