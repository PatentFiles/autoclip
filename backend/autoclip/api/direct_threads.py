"""Publish a local export via an owner-selected Dropbox account and the Threads API."""

from __future__ import annotations

import json
import logging
import time
from uuid import uuid4

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, SecretStr

from . import direct, dropbox_storage
from . import direct_platforms as transport

router = APIRouter(prefix="/api/studio/profiles/{pid}/direct", tags=["Threads"])
BASE = "https://graph.threads.net/v1.0"
log = logging.getLogger(__name__)


class Account(BaseModel):
    token: SecretStr
    dropbox_id: str = Field(min_length=1, max_length=128)


def identity(http, token):
    data = transport.checked(
        http.get(BASE + "/me", headers=transport.bearer(token), params={"fields": "id,username"}),
        "Verifying Threads account",
    )
    if not data.get("id") or not data.get("username"):
        raise HTTPException(409, "Threads did not return the connected account identity.")
    return data


@router.post("/threads")
def connect(pid: str, body: Account):
    direct._account(pid, body.dropbox_id, "dropbox")
    token = body.token.get_secret_value().strip()
    with direct.provider_http() as client:
        user = identity(client, token)
    creds = {"token": token, "dropbox_id": body.dropbox_id, "checked": time.time()}
    return direct.link_account(pid, "threads", user["id"], "@" + user["username"], creds)


def _access(http, pid, aid, expected):
    with direct._session_lock:
        direct._account(pid, aid, "threads")
        creds = direct._credentials(aid)
        if time.time() - creds.get("checked", 0) >= 7 * 86400:
            refreshed = transport.checked(
                http.get(
                    "https://graph.threads.net/refresh_access_token",
                    headers=transport.bearer(creds["token"]),
                    params={"grant_type": "th_refresh_token"},
                ),
                "Refreshing Threads",
            )
            if not refreshed.get("access_token"):
                raise HTTPException(409, "Reconnect the Threads account with a long-lived token.")
            creds = {**creds, "token": refreshed["access_token"], "checked": time.time()}
            if identity(http, creds["token"])["id"] != expected:
                raise HTTPException(409, "Reconnect the selected Threads identity.")
            direct._secret("save", aid, json.dumps(creds))
        return creds


def publish(http, token, source_url, metadata):
    headers = transport.bearer(token)
    r = transport.checked(
        http.post(
            BASE + "/me/threads",
            headers=headers,
            data={
                "media_type": "VIDEO",
                "video_url": source_url,
                "text": metadata["description"],
            },
        ),
        "Preparing Threads video",
    )
    cid = str(r.get("id", ""))
    if not cid.isdecimal():
        raise HTTPException(502, "Threads did not return a video container.")
    for attempt in range(7):
        status = transport.checked(
            http.get(BASE + "/" + cid, headers=headers, params={"fields": "status"}),
            "Checking Threads video",
        ).get("status")
        if status == "FINISHED":
            break
        if status != "IN_PROGRESS" or attempt == 6:
            raise HTTPException(
                409,
                "Threads did not finish processing the video. Check its size, format and account.",
            )
        time.sleep(30)
    post = transport.checked(
        http.post(BASE + "/me/threads_publish", headers=headers, data={"creation_id": cid}),
        "Publishing to Threads",
    )
    ident = str(post.get("id", ""))
    if not ident.isdecimal():
        raise HTTPException(
            502, "Check Threads for the post before retrying. Its final receipt is missing."
        )
    result = {"id": ident, "status": "published"}
    # A missing permalink must not turn an accepted publication into a retry.
    try:
        data = transport.checked(
            http.get(BASE + "/" + ident, headers=headers, params={"fields": "permalink"}),
            "Reading the Threads permalink",
        )
        if data.get("permalink", "").startswith(
            ("https://www.threads.com/", "https://www.threads.net/", "https://threads.com/")
        ):
            result["url"] = data["permalink"]
    except (httpx.RequestError, HTTPException):
        result["warning"] = "Published. The Threads permalink is pending."
    return result


def deliver(pid, aid, account, media, metadata):
    with direct.provider_http() as http:
        creds = _access(http, pid, aid, account["remote_id"])
        storage_id = creds["dropbox_id"]
        direct._account(pid, storage_id, "dropbox")
        with dropbox_storage.client(direct._credentials(storage_id)) as dbx:
            # Each delivery cleans up its own staging copy, preserving source files and archives.
            item = dropbox_storage.archive(dbx, media, "threads-staging", pid, uuid4().hex)
            try:
                link = dbx.files_get_temporary_link(item["id"]).link
                result = publish(http, creds["token"], link, metadata)
            finally:
                try:
                    dbx.files_delete_v2(item["id"])
                except Exception:
                    log.warning("Could not remove the temporary Threads staging file from Dropbox.")
    return result
