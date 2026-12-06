"""Unprivileged HTTP uptime probe for a deployed AutoClip frontend and API.

External scheduler should invoke every 5 minutes, from more than one region.
This probe never submits customer jobs, OAuth tokens, Stripe payments or files.
On failure exit nonzero and let the monitoring provider deliver an alert.
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import UTC, datetime
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


def _origin(value: str) -> str:
    parsed = urlsplit(value.strip())
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
    ):
        raise ValueError("Uptime targets must be HTTPS origins without credentials.")
    return value.strip().rstrip("/")


def probe(origin: str, path: str, *, check_json: bool = False) -> dict:
    base = _origin(origin)
    url = base + path
    started = time.monotonic()
    try:
        with urlopen(
            Request(url, method="GET", headers={"User-Agent": "AutoClip-Uptime/1"}),
            timeout=8,
        ) as response:
            status = int(response.status)
            redirected = urlsplit(response.geturl())
            if redirected.scheme != "https" or redirected.netloc != urlsplit(base).netloc:
                raise ValueError("Unexpected redirect outside monitored HTTPS origin")
            if check_json:
                # Only a very small expected readiness response is required.
                body = response.read(2048)
                data = json.loads(body)
                valid = data.get("service") == "autoclip-cloud" and data.get("status") in (
                    "ready",
                    "ok",
                )
            else:
                valid = True
        passed = status == 200 and valid
        return {
            "target": path,
            "status": status,
            "latency_ms": round((time.monotonic() - started) * 1000, 1),
            "ok": passed,
        }
    except (HTTPError, URLError, OSError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
        return {
            "target": path,
            "ok": False,
            "error_type": type(exc).__name__,
            "latency_ms": round((time.monotonic() - started) * 1000, 1),
        }


def main() -> int:
    cli = argparse.ArgumentParser()
    cli.add_argument("--frontend", required=True)
    cli.add_argument("--api", required=True)
    args = cli.parse_args()
    checks = [
        probe(args.frontend, "/"),
        probe(args.api, "/health", check_json=True),
        probe(args.api, "/ready", check_json=True),
    ]
    result = {
        "time": datetime.now(UTC).isoformat(),
        "status": "ok" if all(check["ok"] for check in checks) else "critical",
        "checks": checks,
    }
    print(json.dumps(result, separators=(",", ":")))
    return 0 if result["status"] == "ok" else 2


if __name__ == "__main__":
    raise SystemExit(main())
