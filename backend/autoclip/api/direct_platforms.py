"""First-party upload protocols for desktop MP4 exports. No hosted media URL is required."""

from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx
from fastapi import HTTPException

from ..pipeline.ffmpeg import probe

GRAPH = "https://graph.facebook.com/v27.0"
BSKY = "https://bsky.social"
VIDEO = "https://video.bsky.app"
TIMEOUT = httpx.Timeout(120.0, connect=10.0)


def http():
    return httpx.Client(timeout=TIMEOUT, follow_redirects=False)


def checked(response, action):
    if not response.is_success:
        # Providers can reflect credentials and private media paths in error bodies.
        status = response.status_code
        hint = (
            " Reconnect this account and check its publishing permissions."
            if status in (400, 401, 403)
            else ""
        )
        raise HTTPException(409 if status < 500 else 502, f"{action} failed (HTTP {status}).{hint}")
    try:
        return response.json()
    except ValueError as exc:
        raise HTTPException(502, f"{action} returned an invalid response.") from exc


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _pds(session):
    for service in (session.get("didDoc") or {}).get("service", []):
        if service.get("type") == "AtprotoPersonalDataServer":
            url = urlsplit(service.get("serviceEndpoint") or "")
            if (
                url.scheme == "https"
                and url.hostname
                and (url.hostname == "bsky.social" or url.hostname.endswith(".bsky.network"))
                and not url.username
                and not url.password
                and url.port in (None, 443)
                and url.path in ("", "/")
                and not url.query
                and not url.fragment
            ):
                return f"https://{url.hostname}"
    return BSKY


def bluesky_login(client, handle, password):
    session = checked(
        client.post(
            BSKY + "/xrpc/com.atproto.server.createSession",
            json={
                "identifier": handle.removeprefix("@"),
                "password": password,
            },
        ),
        "Bluesky sign-in",
    )
    if not session.get("did") or not session.get("refreshJwt") or not session.get("accessJwt"):
        raise HTTPException(502, "Bluesky returned an incomplete session.")
    if not session.get("didDoc") and re.fullmatch(r"did:plc:[a-z2-7]{24}", session["did"]):
        session["didDoc"] = checked(
            client.get("https://plc.directory/" + session["did"]), "Resolving Bluesky account"
        )
    pds = _pds(session)
    if pds == BSKY:
        raise HTTPException(
            409, "Connect a Bluesky-hosted account with a verified personal data server."
        )
    return session, pds


def bluesky_publish(client, session, pds, media, metadata):
    """Preprocess with the video service, then publish the AT Protocol post once."""
    did = session["did"]
    access = bearer(session["accessJwt"])
    auth = checked(
        client.get(
            pds + "/xrpc/com.atproto.server.getServiceAuth",
            headers=access,
            params={
                "aud": "did:web:" + urlsplit(pds).hostname,
                "lxm": "com.atproto.repo.uploadBlob",
                "exp": int(time.time()) + 1800,
            },
        ),
        "Video authorization",
    )
    with media.open("rb") as stream:
        response = client.post(
            VIDEO + "/xrpc/app.bsky.video.uploadVideo",
            headers={
                **bearer(auth["token"]),
                "Content-Type": "video/mp4",
                "Content-Length": str(media.stat().st_size),
            },
            params={"did": did, "name": media.name},
            content=stream,
        )
    # An already processed file can return a BlobRef even on a non-2xx response.
    try:
        job = response.json()
    except ValueError:
        job = {}
    job = job.get("jobStatus", job)
    if not job.get("blob") and not job.get("jobId"):
        checked(response, "Bluesky video upload")
        raise HTTPException(502, "Bluesky returned no video processing receipt.")
    expires = time.monotonic() + 270
    while not job.get("blob"):
        if job.get("state") == "JOB_STATE_FAILED" or time.monotonic() >= expires:
            raise HTTPException(
                409, "Bluesky could not finish processing this video; no post was created."
            )
        time.sleep(2)
        job = checked(
            client.get(VIDEO + "/xrpc/app.bsky.video.getJobStatus", params={"jobId": job["jobId"]}),
            "Bluesky video processing",
        )["jobStatus"]
    body = metadata["description"]
    info = probe(media)
    embed = {"$type": "app.bsky.embed.video", "video": job["blob"]}
    if info.width and info.height:
        embed["aspectRatio"] = {"width": info.width, "height": info.height}
    record = {
        "$type": "app.bsky.feed.post",
        "text": body,
        "createdAt": datetime.now(UTC).isoformat(),
        "embed": embed,
    }
    # Facet offsets count UTF-8 bytes. A plain @string is not a native artist mention.
    facets = []
    for m in re.finditer(r"(?<![\w@])(@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|#[\w]+)", body):
        word = m.group().rstrip(".")
        if word.startswith("#"):
            feature = {"$type": "app.bsky.richtext.facet#tag", "tag": word[1:]}
        else:
            lookup = client.get(
                BSKY + "/xrpc/com.atproto.identity.resolveHandle", params={"handle": word[1:]}
            )
            if not lookup.is_success or not lookup.json().get("did"):
                continue
            feature = {"$type": "app.bsky.richtext.facet#mention", "did": lookup.json()["did"]}
        offset = len(body[: m.start()].encode())
        facets.append(
            {
                "index": {"byteStart": offset, "byteEnd": offset + len(word.encode())},
                "features": [feature],
            }
        )
    if facets:
        record["facets"] = facets
    result = checked(
        client.post(
            pds + "/xrpc/com.atproto.repo.createRecord",
            headers=access,
            json={"repo": did, "collection": "app.bsky.feed.post", "record": record},
        ),
        "Bluesky post",
    )
    uri = result.get("uri", "")
    expected = f"at://{did}/app.bsky.feed.post/"
    if (
        not isinstance(uri, str)
        or not uri.startswith(expected)
        or not re.fullmatch(r"[A-Za-z0-9:._~-]{1,512}", uri[len(expected) :])
    ):
        raise HTTPException(502, "Bluesky returned no matching post receipt. Check the account.")
    return {
        "id": uri,
        "url": f"https://bsky.app/profile/{did}/post/{uri.rsplit('/', 1)[-1]}",
        "status": "published",
    }


def meta_identity(client, token, platform):
    fields = (
        "id,name,category"
        if platform == "facebook"
        else "id,instagram_business_account{id,username}"
    )
    result = checked(
        client.get(GRAPH + "/me", headers=bearer(token), params={"fields": fields}),
        "Meta Page connection",
    )
    if platform == "instagram":
        account = result.get("instagram_business_account") or {}
        if not account.get("username") or not str(account.get("id", "")).isdigit():
            raise HTTPException(
                409, "Connect a professional Instagram account to this Facebook Page first."
            )
        return account["id"], "@" + account["username"]
    if not result.get("category") or not str(result.get("id", "")).isdigit():
        raise HTTPException(
            409, "Use a Facebook Page access token with permission to publish Reels."
        )
    return result["id"], result["name"]


def meta_publish(client, platform, remote, token, media: Path, metadata, options):
    ig = platform == "instagram"
    account_url = GRAPH + "/" + quote(remote, safe="")
    data = (
        {"media_type": "REELS", "upload_type": "resumable", "caption": metadata["description"]}
        if ig
        else {"upload_phase": "start"}
    )
    if ig and options.get("collaborators"):
        data["collaborators"] = json.dumps([s.lstrip("@") for s in options["collaborators"]])
    init = checked(
        client.post(
            account_url + ("/media" if ig else "/video_reels"), headers=bearer(token), data=data
        ),
        "Meta upload setup",
    )
    ident = str(init["id" if ig else "video_id"])
    if not ident.isdigit():
        raise HTTPException(502, "Meta returned an invalid media identifier.")
    route = "ig-api-upload" if ig else "video-upload"
    url = f"https://rupload.facebook.com/{route}/v27.0/{ident}"
    with media.open("rb") as stream:
        size = str(media.stat().st_size)
        checked(
            client.post(
                url,
                headers={
                    "Authorization": "OAuth " + token,
                    "offset": "0",
                    "file_size": size,
                    "Content-Type": "application/octet-stream",
                    "Content-Length": size,
                },
                content=stream,
            ),
            "Meta file transfer",
        )
    if ig:
        for attempt in range(6):
            state = checked(
                client.get(
                    GRAPH + "/" + ident, headers=bearer(token), params={"fields": "status_code"}
                ),
                "Instagram processing",
            ).get("status_code")
            if state == "FINISHED":
                break
            if state != "IN_PROGRESS" or attempt == 5:
                raise HTTPException(
                    409, "Instagram could not finish this Reel; check Meta before retrying."
                )
            time.sleep(60)
        published = checked(
            client.post(
                account_url + "/media_publish", headers=bearer(token), data={"creation_id": ident}
            ),
            "Publishing Instagram Reel",
        )
        remote_id = str(published.get("id", ""))
        if not remote_id.isascii() or not remote_id.isdecimal():
            raise HTTPException(502, "Instagram returned no post ID. Check the account.")
        try:
            row = client.get(
                GRAPH + "/" + remote_id, headers=bearer(token), params={"fields": "permalink"}
            )
            link = row.json().get("permalink") if row.is_success else None
        except (ValueError, httpx.RequestError):
            link = None
        return {"id": remote_id, "url": link, "status": "published"}
    done = checked(
        client.post(
            account_url + "/video_reels",
            headers=bearer(token),
            data={
                "upload_phase": "finish",
                "video_state": "PUBLISHED",
                "video_id": ident,
                "description": metadata["description"],
                "title": metadata["title"],
            },
        ),
        "Publishing Facebook Reel",
    )
    if done.get("success") is not True and not done.get("post_id"):
        raise HTTPException(502, "Facebook did not confirm the Reel submission.")
    return {
        "id": ident,
        "status": "submitted",
        "warning": "Facebook accepted the upload. Check the receipt for publication.",
    }
