"""The only component holding Supabase storage service credentials."""

import os
import time
from urllib.parse import parse_qs, quote, urlsplit

import httpx
from fastapi import HTTPException


def origin():
    return os.environ["SUPABASE_URL"].rstrip("/")


def identity(token):
    # GET /auth/v1/user has no external side effects. One short bounded retry
    # is safe for transient network faults; NEVER reuse this for Stripe POSTs,
    # media uploads or paid GPU submissions with uncertain receipts.
    headers = {
        "apikey": os.environ["SUPABASE_PUBLISHABLE_KEY"],
        "Authorization": "Bearer " + token,
    }
    for attempt in range(2):
        try:
            res = httpx.get(origin() + "/auth/v1/user", headers=headers, timeout=8)
        except httpx.TransportError as exc:
            if attempt == 0:
                time.sleep(0.15)
                continue
            raise HTTPException(503, "Account verification is temporarily unavailable.") from exc
        if res.status_code in (401, 403):
            raise HTTPException(401, "Sign in again.")
        if res.status_code in (429, 502, 503, 504) and attempt == 0:
            time.sleep(0.15)
            continue
        if not res.is_success:
            raise HTTPException(503, "Account verification is temporarily unavailable.")
        # Reject a malformed identity without ever relying on its user data.
        try:
            return res.json()["id"]
        except (KeyError, ValueError, TypeError) as exc:
            raise HTTPException(503, "Account verification is temporarily unavailable.") from exc
    raise HTTPException(503, "Account verification is temporarily unavailable.")


def headers():
    key = os.environ["SUPABASE_SERVER_KEY"]
    result = {"apikey": key}
    if key.startswith("ey"):
        result["Authorization"] = "Bearer " + key
    return result


def signed(path, *, upload=False, ttl=3600):
    prefix = "/object/upload/sign/" if upload else "/object/sign/"
    api = origin() + "/storage/v1"
    response = httpx.post(
        api + prefix + "autoclip-media/" + quote(path, safe="/"),
        headers=headers(),
        json={} if upload else {"expiresIn": ttl},
        timeout=15,
    )
    if not response.is_success:
        raise RuntimeError("Private storage could not issue a media ticket.")
    data = response.json()
    relative = data.get("url") if upload else data.get("signedURL")
    parsed = urlsplit(relative)
    if parsed.netloc or not parsed.path.startswith("/object/"):
        raise RuntimeError("Unexpected storage ticket.")
    token = parse_qs(parsed.query).get("token", [""])[0]
    if not token:
        raise RuntimeError("Storage ticket missing token.")
    return api + relative, token


def store_image(path, raw, content_type="image/png"):
    if content_type not in ("image/png", "image/jpeg"):
        raise ValueError("Unsupported image content type.")
    response = httpx.post(
        origin() + "/storage/v1/object/autoclip-media/" + quote(path, safe="/"),
        content=raw,
        headers={**headers(), "Content-Type": content_type},
        timeout=45,
    )
    if not response.is_success:
        raise RuntimeError("Unable to save generated image.")


def remove_media(path):
    """Delete one owner-validated storage object using the server credential."""
    response = httpx.delete(
        origin() + "/storage/v1/object/autoclip-media/" + quote(path, safe="/"),
        headers=headers(),
        timeout=20,
    )
    if response.status_code not in (200, 204, 404):
        raise RuntimeError("Private media could not be removed.")
