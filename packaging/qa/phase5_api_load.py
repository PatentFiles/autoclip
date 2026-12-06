"""Phase 5 repeatable API load baseline, offline and read-only.

Executes actual hosted ASGI middleware/routes in process. Never points at the
customer's public website, purchases credits or writes to production Supabase.
Reported timings are Windows development-host metrics, NOT cloud SLAs.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

# These QA scripts can be run directly from the authorized repository root.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from cloud.app import app  # noqa: E402
from cloud.security import limiter  # noqa: E402


def percentile(samples: list[float], fraction: float) -> float:
    ordered = sorted(samples)
    if not ordered:
        return 0.0
    return ordered[min(len(ordered) - 1, max(0, math.ceil(len(ordered) * fraction) - 1))]


async def run_batch(path: str, requests: int, concurrent: int, ip: str):
    limiter.clear()
    transport = httpx.ASGITransport(app=app, client=(ip, 18888))
    sem = asyncio.Semaphore(concurrent)
    samples = []
    statuses = []
    started = time.perf_counter()
    async with httpx.AsyncClient(
        transport=transport, base_url="http://asgi-test", timeout=10
    ) as http:

        async def one(_number):
            async with sem:
                start = time.perf_counter()
                response = await http.get(path)
                samples.append((time.perf_counter() - start) * 1000)
                statuses.append(response.status_code)
                if response.status_code == 200 and path == "/v1/catalog":
                    assert response.json().get("monthly")

        await asyncio.gather(*(one(i) for i in range(requests)))
    duration = time.perf_counter() - started
    return {
        "path": path,
        "requests": requests,
        "concurrency": concurrent,
        "duration_s": round(duration, 3),
        "rps": round(requests / max(0.001, duration), 1),
        "p50_ms": round(percentile(samples, 0.5), 2),
        "p95_ms": round(percentile(samples, 0.95), 2),
        "p99_ms": round(percentile(samples, 0.99), 2),
        "status_counts": {str(status): statuses.count(status) for status in sorted(set(statuses))},
    }


async def throttle():
    """One client cannot evade limits by spoofing Forwarded headers."""
    limiter.clear()
    transport = httpx.ASGITransport(app=app, client=("127.1.2.3", 18888))
    accepted = 0
    throttled = 0
    async with httpx.AsyncClient(transport=transport, base_url="http://asgi-test") as http:
        for i in range(190):
            response = await http.get("/v1/catalog", headers={"X-Forwarded-For": f"198.51.100.{i}"})
            if response.status_code == 200:
                accepted += 1
            elif response.status_code == 429:
                throttled += 1
                assert response.headers.get("Retry-After")
            else:
                raise AssertionError(f"Unexpected throttle response: {response.status_code}")
    assert accepted == 180 and throttled == 10, (accepted, throttled)
    return {"accepted": accepted, "rate_limited": throttled}


async def main():
    outcomes = []
    outcomes.append(await run_batch("/health", 500, 30, "127.2.0.1"))
    assert outcomes[-1]["status_counts"] == {"200": 500}
    outcomes.append(await run_batch("/v1/catalog", 150, 20, "127.2.0.2"))
    assert outcomes[-1]["status_counts"] == {"200": 150}
    check = await throttle()
    return {
        "date": datetime.now(UTC).isoformat(),
        "benchmark": "local-ASGI-only",
        "results": outcomes,
        "rate_limit_test": check,
        "note": "Do not interpret local benchmark as deployed RunPod/Stripe latency.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = asyncio.run(main())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, indent=2), encoding="utf8")
    print(json.dumps(output, indent=2))
