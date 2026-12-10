"""Operational boundaries: readiness, fail-closed configuration and safe JSON logs.

Never include DATABASE_URL, authorization tokens, webhook bodies, OAuth codes,
signed Storage URLs, IPs or arbitrary query strings in application logs.
Readiness intentionally does not invoke paid providers or modify customer data.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import sys
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from fastapi import HTTPException

LOG = logging.getLogger("autoclip.operations")
SECRETS = re.compile(
    r"(?i)((?:[?&](?:token|code|access_token|refresh_token|api_key|apikey|"
    r"signature|key|state)=|authorization\s*:\s*bearer\s+))[^\s&]+"
)
BEARERS = re.compile(
    r"(?<![A-Za-z0-9])(?:sk_(?:live|test)_[A-Za-z0-9]{12,}|"
    r"sk-(?:proj-)?[A-Za-z0-9_-]{24,})"
)
ALLOWED_EXTRA = (
    "request_id",
    "http_method",
    "route",
    "status_code",
    "duration_ms",
    "error_type",
    "component",
)


def _https_origin(value: str, *, allow_local: bool = False) -> bool:
    try:
        parsed = urlsplit(value)
        return (
            parsed.scheme == ("https" if not allow_local else parsed.scheme)
            and (
                parsed.scheme == "https"
                or (
                    allow_local
                    and parsed.scheme == "http"
                    and parsed.hostname in ("localhost", "127.0.0.1")
                )
            )
            and bool(parsed.hostname)
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment
            and parsed.path in ("", "/")
        )
    except ValueError:
        return False


def deployment_problems(env: Mapping[str, str] | None = None) -> list[str]:
    """Return only variable NAMES/requirements; never disclose their values."""
    config = os.environ if env is None else env
    stage = config.get("AUTOCLIP_ENV", "development").lower()
    if stage not in ("production", "staging"):
        return [] if stage in ("development", "test") else ["AUTOCLIP_ENV"]

    required = (
        "SUPABASE_URL",
        "SUPABASE_PUBLISHABLE_KEY",
        "SUPABASE_SERVER_KEY",
        "DATABASE_URL",
        "WEB_ORIGIN",
        "CLOUD_API_PUBLIC_URL",
        "CREDENTIAL_KEK",
    )
    problems = [name for name in required if not config.get(name, "").strip()]
    for name in ("SUPABASE_URL", "WEB_ORIGIN", "CLOUD_API_PUBLIC_URL"):
        raw = config.get(name, "").strip()
        if raw and not _https_origin(raw):
            problems.append(name + ": HTTPS base URL required")

    for origin in config.get("WEB_ORIGINS", "").split(","):
        if origin.strip() and not _https_origin(origin.strip()):
            problems.append("WEB_ORIGINS: exact HTTPS base URLs required")
    if config.get("AUTOCLIP_EDITING_BACKEND", "cpu") not in ("cpu", "runpod"):
        problems.append("AUTOCLIP_EDITING_BACKEND: cpu or runpod required")
    for flag in (
        "AUTOCLIP_CPU_WORKER_ENABLED",
        "AUTOCLIP_DESKTOP_ENABLED",
        "AUTOCLIP_ENABLE_GENERATION",
    ):
        if config.get(flag, "0") not in ("0", "1"):
            problems.append(flag + ": must be 0 or 1")

    if (
        config.get("AUTOCLIP_EDITING_BACKEND", "cpu") == "cpu"
        and config.get("AUTOCLIP_CPU_WORKER_ENABLED") == "1"
    ):
        cpu_token = config.get("AUTOCLIP_CPU_WORKER_TOKEN", "")
        if (
            len(cpu_token) < 32
            or len(cpu_token) > 256
            or not cpu_token.isascii()
            or any(c.isspace() for c in cpu_token)
        ):
            problems.append(
                "AUTOCLIP_CPU_WORKER_TOKEN: dedicated random token of 32-256 characters required"
            )

    dsn = config.get("DATABASE_URL", "")
    if dsn:
        try:
            parsed = urlsplit(dsn)
            modes = parse_qs(parsed.query).get("sslmode", [])
            if (
                parsed.scheme not in ("postgresql", "postgres")
                or not parsed.hostname
                or not parsed.path.strip("/")
                or not modes
                or modes[0] not in ("require", "verify-ca", "verify-full")
            ):
                problems.append("DATABASE_URL: TLS-enforced PostgreSQL URL required")
        except ValueError:
            problems.append("DATABASE_URL: invalid URL")

    # The master key encrypts user/provider access tokens and MUST remain
    # identical across API, dispatcher and automation deployments.
    key = config.get("CREDENTIAL_KEK", "")
    if key:
        try:
            unsealed = base64.urlsafe_b64decode(key + "=" * (-len(key) % 4))
            if len(unsealed) != 32:
                problems.append("CREDENTIAL_KEK: must decode to 32 bytes")
        except (ValueError, base64.binascii.Error):
            problems.append("CREDENTIAL_KEK: invalid base64")

    if (
        config.get("SUPABASE_SERVER_KEY", "").strip()
        == config.get("SUPABASE_PUBLISHABLE_KEY", "").strip()
        and config.get("SUPABASE_SERVER_KEY", "").strip()
    ):
        problems.append("SUPABASE_SERVER_KEY: must differ from public key")

    if config.get("ENFORCE_UNIT_ECONOMICS") != "1":
        problems.append("ENFORCE_UNIT_ECONOMICS: must be 1")
    try:
        margin = Decimal(config.get("TARGET_GROSS_MARGIN", ""))
        if not margin.is_finite() or not 0 < margin < 1:
            problems.append("TARGET_GROSS_MARGIN: must be between 0 and 1")
    except (InvalidOperation, ValueError):
        problems.append("TARGET_GROSS_MARGIN: required decimal")

    # Warn about a stage pointed at the actual published public site. Staging
    # must use its own origin to prevent OAuth callbacks reaching customers.
    if stage == "staging" and config.get("WEB_ORIGIN", "").strip() == (
        "https://autoclip.bolt.host"
    ):
        problems.append("WEB_ORIGIN: staging must use a distinct origin")

    return list(dict.fromkeys(problems))


def require_deployment_configuration(env: Mapping[str, str] | None = None) -> None:
    problems = deployment_problems(env)
    if problems:
        raise RuntimeError("AutoClip deployment preflight failed: " + "; ".join(problems))


def db_ready() -> bool:
    """One small, read-only query; never initialize accounts or touch Storage."""
    from . import store

    try:
        with store.connection() as db:
            result = db.execute("select 1 as ready").fetchone()
        return bool(result and result["ready"] == 1)
    except Exception as exc:
        LOG.warning(
            "readiness_probe_failed",
            extra={"error_type": type(exc).__name__, "component": "database"},
        )
        return False


def check_readiness() -> dict[str, str]:
    if deployment_problems():
        raise HTTPException(503, "Service deployment configuration is incomplete.")
    try:
        ready = db_ready()
    except Exception as exc:
        LOG.warning(
            "unexpected_readiness_probe_failure",
            extra={"error_type": type(exc).__name__, "component": "database"},
        )
        ready = False
    if not ready:
        raise HTTPException(503, "Database dependency is unavailable.")
    return {"status": "ready", "service": "autoclip-cloud"}


def _scrub(message: str) -> str:
    return BEARERS.sub("[REDACTED]", SECRETS.sub(r"\1[REDACTED]", message))[:500]


class SafeJSONFormatter(logging.Formatter):
    """A portable stdout JSON formatter, with zero raw headers or URL queries."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "event": _scrub(record.getMessage()),
        }
        for key in ALLOWED_EXTRA:
            value = getattr(record, key, None)
            if value is not None and isinstance(value, (str, int, float)):
                payload[key] = _scrub(value) if isinstance(value, str) else value
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=True)


def configure_logging(component: str) -> None:
    root = logging.getLogger()
    # One service process, one stdout formatter. Do not duplicate handlers
    # on retries or application restarts.
    if any(getattr(h, "_autoclip_json", False) for h in root.handlers):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(SafeJSONFormatter())
    handler._autoclip_json = True  # type: ignore[attr-defined]
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    LOG.info("structured_logging_ready", extra={"component": component})


class RequestObservabilityMiddleware:
    """Every response receives a server-created correlation ID; no user query logs."""

    def __init__(self, app):
        self.app = app
        self.log = logging.getLogger("autoclip.http")

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)

        request_id = uuid4().hex
        start = time.monotonic()
        status = 500

        async def traced_send(message):
            nonlocal status
            if message.get("type") == "http.response.start":
                status = message["status"]
                message = {
                    **message,
                    "headers": list(message.get("headers", []))
                    + [(b"x-request-id", request_id.encode("ascii"))],
                }
            await send(message)

        failure = None
        try:
            return await self.app(scope, receive, traced_send)
        except Exception as exc:
            failure = type(exc).__name__
            raise
        finally:
            route = scope.get("route")
            template = getattr(route, "path", "/unmatched")
            # FastAPI route templates have path placeholders, no user values.
            if not isinstance(template, str) or not template.startswith("/"):
                template = "/unmatched"
            extra = {
                "request_id": request_id,
                "http_method": scope.get("method", "GET"),
                "route": template,
                "status_code": status,
                "duration_ms": round((time.monotonic() - start) * 1000, 2),
                "component": "api",
            }
            if failure:
                extra["error_type"] = failure
            self.log.log(
                logging.WARNING if status >= 500 else logging.INFO,
                "http_request",
                extra=extra,
            )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Check AutoClip deployment configuration")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.check:
        require_deployment_configuration()
        print("AutoClip deployment configuration passed.")
