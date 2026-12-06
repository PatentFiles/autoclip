"""Paid-conversion referrals and rate-limited verified email invitations.

Credits are NEVER minted from the browser, a signup, a click or a checkout
redirect. The billing webhook calls reward_paid_referral after a paid invoice.
"""

import hashlib
import hmac
import os
from email.utils import parseaddr
from uuid import UUID

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field

from . import store


def reward_paid_referral(db, paying_user: UUID) -> bool:
    """Run inside the verified paid invoice transaction with account row locking."""
    record = db.execute(
        "select * from autoclip_private.referral_attributions where referred_user_id=%s for update",
        (paying_user,),
    ).fetchone()
    if not record or record["first_paid_at"]:
        return False
    owner = record["referrer_user_id"]
    # A configurable award, NOT a free month: limit cost to a measured credit budget.
    award = max(0, min(50000, int(os.getenv("REFERRAL_REWARD_CREDITS") or 0)))
    db.execute(
        "update autoclip_private.referral_attributions set first_paid_at=now() "
        "where referred_user_id=%s",
        (paying_user,),
    )
    if award < 1:
        return False
    # Additional abuse protection: at most five rewarded customers per referrer
    # in a rolling 30-day interval; payment provenance remains the primary gate.
    paid_count = db.execute(
        "select count(*) as count from autoclip_private.referral_rewards "
        "where rewarded_user_id=%s and rewarded_user_id<>referred_user_id "
        "and granted_at>now()-interval '30 days'",
        (owner,),
    ).fetchone()["count"]
    if paid_count >= 5:
        return False
    for recipient in (owner, paying_user):
        source = f"referral:{paying_user}:{recipient}"
        if store.grant(db, recipient, source, award, "referral"):
            db.execute(
                "insert into autoclip_private.referral_rewards"
                "(source_id,referred_user_id,rewarded_user_id,credits) "
                "values(%s,%s,%s,%s) on conflict do nothing",
                (source, paying_user, recipient, award),
            )
            db.execute(
                "insert into public.autoclip_notifications(user_id,kind,title,body,href)"
                " values(%s,'referral','Referral bonus earned',%s,'/billing')",
                (recipient, f"{award} processing credits were added to your balance."),
            )
    return True


class Invitations(BaseModel):
    emails: list[str] = Field(min_length=1, max_length=5)


def digest_address(address: str) -> str:
    pepper = os.environ["INVITE_HASH_PEPPER"].encode()
    return hmac.new(pepper, address.lower().encode(), hashlib.sha256).hexdigest()


def send_invitations(uid: UUID, addresses: list[str]):
    if not all(
        os.getenv(k)
        for k in ("RESEND_API_KEY", "RESEND_FROM_EMAIL", "INVITE_HASH_PEPPER", "WEB_ORIGIN")
    ):
        raise HTTPException(
            503,
            (
                "Automatic invitations aren't configured. "
                "Use your email app to share the referral link."
            ),
        )
    normalized = list(dict.fromkeys(a.strip().lower() for a in addresses))
    if not 1 <= len(normalized) <= 5:
        raise HTTPException(422, "Add one to five email addresses.")
    for address in normalized:
        parsed = parseaddr(address)[1]
        if (
            parsed != address
            or len(address) > 254
            or len(address.rsplit("@", 1)) != 2
            or "." not in address.rsplit("@", 1)[-1]
        ):
            raise HTTPException(422, "Enter valid email addresses.")
    with store.connection() as db:
        code = db.execute(
            "select code from public.autoclip_referral_codes where user_id=%s", (uid,)
        ).fetchone()
        if code is None:
            raise HTTPException(409, "Create your referral link first.")
        # Serialize invites per owner across devices so rate limits cannot race.
        store.account(db, uid, True)
        used = db.execute(
            "select count(*) as total from autoclip_private.referral_invites "
            "where user_id=%s and created_at>now()-interval '24 hours'",
            (uid,),
        ).fetchone()["total"]
        if used + len(normalized) > 20:
            raise HTTPException(429, "Daily invitation limit reached (20 addresses).")
        digests = [digest_address(a) for a in normalized]
        for fingerprint in digests:
            exists = db.execute(
                "select 1 from autoclip_private.referral_invites where user_id=%s "
                "and recipient_hash=%s and created_at>now()-interval '24 hours'",
                (uid, fingerprint),
            ).fetchone()
            if exists:
                raise HTTPException(
                    409, "An invitation was already sent to one of these addresses today."
                )
        # Do not expose invite recipient addresses or provider tokens to client tables.
        from urllib.parse import urlencode

        url = (
            os.environ["WEB_ORIGIN"].rstrip("/") + "/?" + urlencode({"ref": code["code"]}) + "#/new"
        )
        message = (
            "Try AutoClip for short videos and channel management.\nJoin with my referral link:\n"
            + url
        )
        # One API request with separate recipients obscures other friends' addresses.
        # Send one-by-one, only record successful deliveries.
        success = 0
        with httpx.Client(timeout=15) as client:
            for address, fingerprint in zip(normalized, digests, strict=True):
                response = client.post(
                    "https://api.resend.com/emails",
                    headers={"Authorization": "Bearer " + os.environ["RESEND_API_KEY"]},
                    json={
                        "from": os.environ["RESEND_FROM_EMAIL"],
                        "to": [address],
                        "subject": "A creator invited you to AutoClip",
                        "text": message,
                    },
                )
                if not response.is_success:
                    raise HTTPException(
                        502,
                        (
                            f"Email provider accepted {success} invitation(s), "
                            "but could not deliver the next."
                        ),
                    )
                db.execute(
                    "insert into autoclip_private.referral_invites(user_id,recipient_hash) "
                    "values(%s,%s)",
                    (uid, fingerprint),
                )
                success += 1
    return {"sent": success}
