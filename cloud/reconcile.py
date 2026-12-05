"""Operator recovery for ambiguous jobs. Restoring a known receipt polls it without resubmitting."""

import argparse
from uuid import UUID

from . import providers, store


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("job_id", type=UUID)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--receipt", help="Confirmed RunPod or Higgsfield ID to poll")
    action.add_argument(
        "--release",
        action="store_true",
        help="Release the hold after verifying the provider outcome",
    )
    options = parser.parse_args()
    with store.connection() as db:
        owner = db.execute(
            "select user_id from public.autoclip_jobs where id=%s", (options.job_id,)
        ).fetchone()
        if not owner:
            raise SystemExit("Job not found")
        store.account(db, owner["user_id"], True)
        row = db.execute(
            "select * from public.autoclip_jobs where id=%s for update", (options.job_id,)
        ).fetchone()
        if row["status"] != "review":
            raise SystemExit("This command applies to review jobs only")
        if options.receipt:
            if not row["capability"].startswith(("runpod-", "higgsfield-")):
                raise SystemExit("This provider has no pollable receipt")
            receipt = providers.identifier(options.receipt)
            db.execute(
                """update public.autoclip_jobs set status='running',error=null,provider_id=%s,
                          poll_lease_until=null,updated_at=now() where id=%s""",
                (receipt, options.job_id),
            )
        elif options.release:
            store.settle(
                db,
                options.job_id,
                False,
                error="Operator reviewed the request and released its credits.",
            )


if __name__ == "__main__":
    main()
