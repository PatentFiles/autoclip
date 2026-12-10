"""Run separately from the HTTP API. Losing a paid submit response never causes a second charge."""

import argparse
import logging
import os
import time

import httpx

from . import providers, store
from .core import CAPS, SECRET_ENV, envelope
from .operations import configure_logging, require_deployment_configuration

log = logging.getLogger("autoclip.cloud.worker")


def claim():
    with store.connection() as db:
        # A crash in this interval may be before or after the vendor accepted a paid request.
        db.execute(
            "update public.autoclip_jobs set status='review',error='Submission receipt "
            "was interrupted. Check the vendor dashboard before "
            "resolving.',updated_at=now()\n                      where "
            "status='submitting' and updated_at<now()-interval '20 minutes'"
        )
        row = db.execute(
            "select * from public.autoclip_jobs where "
            "coalesce(payload->>'compute_target','cloud')<>'local' and "
            "coalesce(payload->>'_editing_backend','runpod')<>'cpu' and (status='queued' "
            "or\n                "
            "          (status='running' and (poll_lease_until is null or "
            "poll_lease_until<now()) and updated_at<now()-interval '15 seconds')\n        "
            "                  ) order by updated_at limit 1 for update skip locked"
        ).fetchone()
        if not row:
            return None
        new = "submitting" if row["status"] == "queued" else "running"
        db.execute(
            (
                "update public.autoclip_jobs set "
                "status=%s,updated_at=now(),poll_lease_until=now()+interval '20 minutes' "
                "where id=%s"
            ),
            (new, row["id"]),
        )
    return row


def credential(job):
    provider = CAPS[job["capability"]].provider
    if job["funding"] == "company":
        value = os.getenv(SECRET_ENV[provider])
    else:
        with store.connection() as db:
            row = db.execute(
                (
                    "select ciphertext from autoclip_private.credentials where "
                    "user_id=%s and provider=%s"
                ),
                (job["user_id"], provider),
            ).fetchone()
        value = envelope(job["user_id"], provider, blob=row["ciphertext"]) if row else None
    if not value:
        raise providers.Rejected("Provider credential is unavailable.")
    return value


def review(db, jid, message):
    db.execute(
        """update public.autoclip_jobs set status='review',error=%s,updated_at=now()
                  where id=%s and status not in('completed','failed')""",
        (message, jid),
    )


def tick(client):
    job = claim()
    if job is None:
        return False
    jid = job["id"]
    new = job["status"] == "queued"
    try:
        if new:
            with store.connection() as db:
                from fastapi import HTTPException

                try:
                    store.require_plan(store.account(db, job["user_id"], True))
                except HTTPException:
                    store.settle(
                        db,
                        jid,
                        False,
                        error="The subscription or payment status changed before this job started.",
                    )
                    return True
        try:
            key = credential(job)
        except Exception:
            if new:
                with store.connection() as db:
                    store.settle(db, jid, False, error="Provider credential is unavailable.")
            else:
                with store.connection() as db:
                    review(db, jid, "Restore the provider connection to reconcile this receipt.")
            return True
        if new:
            receipt, result = providers.submit(client, job, key)
            if receipt:
                with store.connection() as db:
                    db.execute(
                        (
                            "update public.autoclip_jobs set "
                            "status='running',provider_id=%s,poll_lease_until=null,update"
                            "d_at=now()\n                                  where id=%s "
                            "and status in ('submitting','review')"
                        ),
                        (receipt, jid),
                    )
                return True
        else:
            result = providers.poll(client, job, key)
            if result is None:
                if job["created_at"].timestamp() < time.time() - 86400:
                    with store.connection() as db:
                        review(
                            db, jid, "Provider is still pending after 24 hours. Check the receipt."
                        )
                return True
        with store.connection() as db:
            # An accepted receipt alone is not proof that every paid clip was
            # uploaded. Verify all private objects together, not only the first
            # video, before settling credits and marking the project complete.
            paths = [result["path"]] if result.get("path") else []
            if result.get("clips"):
                paths.extend(c["path"] for c in result["clips"])
            paths = list(dict.fromkeys(paths))
            if paths:
                found = db.execute(
                    "select count(*) as n from storage.objects "
                    "where bucket_id='autoclip-media' and name=any(%s)",
                    (paths,),
                ).fetchone()["n"]
                if found != len(paths):
                    raise ValueError("Generated media object missing")
            store.settle(db, jid, True, result=result)
    except providers.Rejected as exc:
        with store.connection() as db:
            store.settle(db, jid, False, error=str(exc))
    except Exception as exc:
        # Do not log request headers, payloads, signed URLs, credentials, or provider responses.
        log.warning("job %s encountered %s", jid, type(exc).__name__)
        if new:
            with store.connection() as db:
                review(db, jid, "Submission outcome is uncertain. Check the provider dashboard.")
        elif job["created_at"].timestamp() < time.time() - 86400:
            with store.connection() as db:
                review(db, jid, "Provider receipt or result needs operator review.")
    finally:
        if not new:
            with store.connection() as db:
                db.execute(
                    (
                        "update public.autoclip_jobs set poll_lease_until=null where "
                        "id=%s and status='running'"
                    ),
                    (jid,),
                )
    return True


def main():
    require_deployment_configuration()
    if os.getenv("AUTOCLIP_ENV") in ("production", "staging"):
        configure_logging("autoclip-dispatcher")
    args = argparse.ArgumentParser()
    args.add_argument("--once", action="store_true")
    opts = args.parse_args()
    with httpx.Client(timeout=httpx.Timeout(180, connect=12)) as client:
        while True:
            worked = tick(client)
            if opts.once:
                break
            if not worked:
                time.sleep(2)


if __name__ == "__main__":
    main()
