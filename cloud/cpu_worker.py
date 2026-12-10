"""Isolated CPU media worker using a narrowly scoped HTTPS queue credential.

The API retains the database, Supabase server key, ledger and object-signing
privileges. This process receives only signed input/output tickets for its
claimed edit and returns a verifiable receipt. It never opens a DB connection.
"""

from __future__ import annotations

import argparse
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from .operations import configure_logging
from .worker.handler import handler

log = logging.getLogger("autoclip.cpu-worker")
FORBIDDEN_SECRETS = (
    "DATABASE_URL",
    "CREDENTIAL_KEK",
    "SUPABASE_SERVER_KEY",
    "SUPABASE_SERVICE_ROLE_KEY",
    "STRIPE_API_KEY",
    "STRIPE_WEBHOOK_SECRET",
    "RUNPOD_API_KEY",
)


@dataclass(frozen=True)
class WorkerConfig:
    api_origin: str
    supabase_url: str
    token: str = field(repr=False)


def https_origin(value: str, label: str) -> str:
    try:
        parsed = urlsplit(value)
        valid = (
            parsed.scheme == "https"
            and parsed.hostname
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment
            and parsed.path in ("", "/")
            and parsed.port in (None, 443)
        )
    except ValueError:
        valid = False
    if not valid:
        raise RuntimeError(label + " must be an HTTPS origin.")
    return value.rstrip("/")


def configuration(env=None) -> WorkerConfig:
    config = os.environ if env is None else env
    unexpected = [key for key in FORBIDDEN_SECRETS if config.get(key)]
    if unexpected:
        # A configuration error must not turn this worker back into a broadly
        # privileged server. Names only: never log actual secret values.
        raise RuntimeError(
            "Remove API-only credentials from the CPU worker: " + ", ".join(unexpected)
        )
    token = config.get("AUTOCLIP_CPU_WORKER_TOKEN", "")
    if not 32 <= len(token) <= 256 or not token.isascii() or any(c.isspace() for c in token):
        raise RuntimeError("AUTOCLIP_CPU_WORKER_TOKEN must be a dedicated random token.")
    return WorkerConfig(
        https_origin(config.get("AUTOCLIP_API_ORIGIN", ""), "AUTOCLIP_API_ORIGIN"),
        https_origin(config.get("SUPABASE_URL", ""), "SUPABASE_URL"),
        token,
    )


def request(client: httpx.Client, config: WorkerConfig, path: str, body=None) -> dict:
    if not path.startswith("/internal/compute/") or "?" in path or ".." in path:
        raise ValueError("Invalid CPU worker API path.")
    result = client.post(
        config.api_origin + path,
        json=body or {},
        headers={"Authorization": "Bearer " + config.token},
    )
    result.raise_for_status()
    value = result.json()
    if not isinstance(value, dict):
        raise ValueError("Unexpected CPU queue response.")
    return value


def settle(client, config, path, body):
    """Retry the same receipt after lost acknowledgements; never rerender it."""
    for attempt in range(4):
        try:
            return request(client, config, path, body)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code < 500:
                raise
        except httpx.RequestError:
            pass
        if attempt < 3:
            time.sleep(min(2**attempt, 4))
    raise RuntimeError("The CPU render receipt could not be acknowledged.")


def tick(client: httpx.Client, config: WorkerConfig) -> bool:
    task = request(client, config, "/internal/compute/claim")
    if not task.get("job_id"):
        return False
    jid = str(UUID(task["job_id"]))
    lease = {"lease_token": task["lease_token"]}
    base = f"/internal/compute/jobs/{jid}"
    stopped = threading.Event()
    lost = threading.Event()

    def renew():
        while not stopped.wait(45):
            try:
                request(client, config, base + "/heartbeat", lease)
            except Exception as exc:
                log.warning("Worker lease renewal failed: %s", type(exc).__name__)
                lost.set()
                return

    thread = threading.Thread(target=renew, name="render-lease", daemon=True)
    thread.start()
    try:
        manifest = {**task["input"], "hardware": "cpu"}
        if (
            manifest.get("operation") not in {"clip", "podcast", "podcast-session", "music-video"}
            or str(UUID(manifest["job_id"])) != jid
        ):
            raise ValueError("The CPU worker accepts only assigned editing jobs.")
        result = handler({"input": manifest})
        if lost.is_set():
            log.warning("A render finished after losing its lease; settlement withheld.")
            return True
        if result.get("error"):
            settle(client, config, base + "/fail", {**lease, "error": "Media processing failed."})
        else:
            settle(client, config, base + "/complete", {**lease, "result": result})
    except Exception as exc:
        log.warning("CPU processing failed: %s", type(exc).__name__)
        try:
            settle(client, config, base + "/fail", {**lease, "error": "Media processing failed."})
        except Exception:
            log.warning("Failed render not acknowledged; API lease expiry will release credits.")
    finally:
        stopped.set()
        thread.join(timeout=2)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    config = configuration()
    configure_logging("autoclip-cpu-worker")
    os.environ["SUPABASE_URL"] = config.supabase_url
    with httpx.Client(
        timeout=httpx.Timeout(30, connect=10), follow_redirects=False, trust_env=False
    ) as client:
        while True:
            try:
                worked = tick(client, config)
            except Exception as exc:
                log.warning("CPU queue unavailable: %s", type(exc).__name__)
                worked = False
            if args.once:
                break
            if not worked:
                time.sleep(3)


if __name__ == "__main__":
    main()
