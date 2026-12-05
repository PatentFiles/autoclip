"""Reddit installed-app OAuth and native video submissions through PRAW."""

from __future__ import annotations

import html
import json
import os
import re
import secrets
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import praw
import prawcore
import requests
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from praw.models import PostMedia
from pydantic import BaseModel, Field

from .. import paths
from . import direct, studio

router = APIRouter(tags=["Reddit"])
BASE = "/api/studio/profiles/{pid}/direct/reddit"
CALLBACK = "http://localhost:8000/connect/reddit"
SCOPES = ("identity", "read", "submit", "flair")
_pending = {}
_lock = threading.Lock()
_account_locks = {}


class AppConfig(BaseModel):
    client_id: str = Field(pattern=r"^[A-Za-z0-9_-]{5,150}$")
    developer: str = Field(pattern=r"^[A-Za-z0-9_-]{3,20}$")


def read_settings():
    for path in (
        paths.root() / "reddit-app.json",
        Path(__file__).resolve().parents[1] / "assets/reddit-app.json",
    ):
        if path.is_file():
            return AppConfig.model_validate_json(path.read_text(encoding="utf-8"))
    return None


@router.get(BASE + "/config")
def config(pid: str):
    studio.ensure_profile(pid)
    app = read_settings()
    return {
        "configured": bool(app),
        "developer": app.developer if app else "",
        "callback": CALLBACK,
    }


@router.put(BASE + "/config")
def save_config(pid: str, body: AppConfig):
    studio.ensure_profile(pid)
    folder = paths.root()
    folder.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as temp:
        temp.write(body.model_dump_json())
    os.replace(temp.name, folder / "reddit-app.json")
    return config(pid)


@contextmanager
def session(app, refresh=None, on_refresh=None):
    with requests.Session() as transport:
        # Reddit may rotate a refresh token. Capture it from the exact token endpoint
        # without accessing PRAW internals or logging the OAuth response.
        def rotate(response, *args, **kwargs):
            url = urlsplit(response.url)
            if (
                on_refresh
                and url.hostname == "www.reddit.com"
                and url.path == "/api/v1/access_token"
                and response.ok
            ):
                token = response.json().get("refresh_token")
                if token:
                    on_refresh(token)

        transport.hooks["response"].append(rotate)
        client = praw.Reddit(
            client_id=app.client_id,
            client_secret=None,
            redirect_uri=CALLBACK,
            refresh_token=refresh,
            check_for_updates=False,
            user_agent=f"desktop:autoclip:v1 (by /u/{app.developer})",
            requestor_kwargs={"session": transport, "timeout": 60},
        )
        try:
            yield client
        except praw.exceptions.WebSocketException as exc:
            raise HTTPException(
                409, "Reddit did not confirm the post. Check the subreddit before retrying."
            ) from exc
        except praw.exceptions.RedditAPIException as exc:
            # Error types are public tags such as SUBREDDIT_NOTALLOWED or RATELIMIT.
            tags = ", ".join(sorted({x.error_type for x in exc.items}))
            raise HTTPException(
                422, "Reddit declined the submission (" + tags + "). Check this community’s rules."
            ) from exc
        except prawcore.OAuthException as exc:
            raise HTTPException(
                409, "Reconnect the Reddit account and grant access to the approved app."
            ) from exc
        except (
            prawcore.PrawcoreException,
            praw.exceptions.PRAWException,
            requests.RequestException,
        ) as exc:
            raise HTTPException(
                502,
                (
                    "Reddit could not confirm the request. Check the account and "
                    "connection before "
                    "retrying."
                ),
            ) from exc


@router.post(BASE + "/connect")
def begin(pid: str):
    studio.ensure_profile(pid)
    app = read_settings()
    if not app:
        raise HTTPException(409, "Set up the approved Reddit installed app first.")
    state = secrets.token_urlsafe(32)
    with _lock:
        now = time.monotonic()
        for key in list(_pending):
            if _pending[key][0] <= now:
                del _pending[key]
        if len(_pending) >= 32:
            raise HTTPException(429, "Finish an open Reddit connection first.")
        _pending[state] = (now + 600, pid, app)
    with session(app) as reddit:
        url = reddit.auth.url(scopes=list(SCOPES), state=state, duration="permanent")
    return {"url": url}


def finish(state, code):
    with _lock:
        item = _pending.pop(state, None)
    if not item or item[0] <= time.monotonic() or not code:
        raise HTTPException(
            409, "Reddit sign-in expired or was declined. Connect again from AutoClip."
        )
    _, pid, app = item
    with session(app) as reddit:
        refresh = reddit.auth.authorize(code)
        if not refresh or not set(SCOPES) <= reddit.auth.scopes():
            raise HTTPException(409, "Grant permanent access and the requested Reddit permissions.")
        user = reddit.user.me()
        if not user or not user.id:
            raise HTTPException(409, "Reddit did not return an account identity.")
        return direct.link_account(
            pid,
            "reddit",
            str(user.id),
            "u/" + str(user.name),
            {**app.model_dump(), "refresh_token": refresh},
        )


@router.get("/connect/reddit", response_class=HTMLResponse)
def callback(request: Request, state: str = "", code: str = ""):
    if request.url.hostname not in {"localhost", "127.0.0.1", "::1", "testserver"}:
        raise HTTPException(400, "Open the Reddit callback on the computer running AutoClip.")
    try:
        result = finish(state, code)
        status, message = 200, result["label"] + " connected to AutoClip."
    except HTTPException as exc:
        status, message = exc.status_code, str(exc.detail)
    return HTMLResponse(
        "<!doctype html><html lang=en><meta charset=utf-8><title>AutoClip Desktop</title>"
        "<h1>Reddit connection</h1><p>" + html.escape(message) + "</p>"
        '<a href="/profiles">Return to Profiles and connections</a></html>',
        status_code=status,
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            ("Content-Security-Policy"): (
                "default-src 'none'; base-uri 'none'; frame-ancestors 'none'"
            ),
        },
    )


@contextmanager
def account_client(pid, aid):
    # Serialize refreshes for this local connection, including a possible token rotation.
    with _lock:
        lock = _account_locks.setdefault(aid, threading.Lock())
    with lock:
        account = direct._account(pid, aid, "reddit")
        creds = direct._credentials(aid)
        app = AppConfig.model_validate(creds)

        def rotated(value):
            if creds["refresh_token"] != value:
                creds["refresh_token"] = value
                with direct._session_lock:
                    direct._account(pid, aid, "reddit")
                    direct._secret("save", aid, json.dumps(creds))

        with session(app, creds["refresh_token"], rotated) as reddit:
            user = reddit.user.me()
            if not user or str(user.id) != account["remote_id"]:
                raise HTTPException(409, "Reconnect the intended Reddit identity.")
            yield reddit


def validate_options(options):
    name = str(options.get("subreddit", "")).strip().strip("/").removeprefix("r/").rstrip("/")
    if not re.fullmatch(r"[A-Za-z0-9_]{2,21}", name):
        raise HTTPException(422, "Choose a subreddit name, such as r/Filmmakers.")
    flair = str(options.get("flair_id") or "")
    if flair and not re.fullmatch(r"[0-9A-Fa-f-]{36}", flair):
        raise HTTPException(422, "Choose a valid subreddit post flair.")
    return name


def community(reddit, name):
    sub = reddit.subreddit(name)
    requirements = sub.post_requirements()
    flairs = reddit.get("/r/" + name + "/api/link_flair_v2")
    return sub, {
        "allows_media": bool(getattr(sub, "allow_videos", False)),
        "flair_required": bool(requirements.get("is_flair_required")),
        "flairs": [
            {"id": f["id"], "name": f.get("text") or f["id"]}
            for f in flairs
            if isinstance(f, dict) and f.get("id") and not f.get("mod_only")
        ],
    }


@router.get(BASE + "/accounts/{aid}/community/{name}")
def rules(pid: str, aid: str, name: str):
    name = validate_options({"subreddit": name})
    with account_client(pid, aid) as reddit:
        return community(reddit, name)[1]


def deliver(pid, aid, account, media, metadata, options, cover):
    name = validate_options(options)
    if not cover or not Path(cover).is_file():
        raise HTTPException(422, "Choose the Reddit thumbnail in the clip editor.")
    with account_client(pid, aid) as reddit:
        sub, rules = community(reddit, name)
        if not rules["allows_media"]:
            raise HTTPException(422, "This community does not accept native video posts.")
        flair = options.get("flair_id") or None
        if (flair or rules["flair_required"]) and not any(
            f["id"] == flair for f in rules["flairs"]
        ):
            raise HTTPException(422, "Choose an available post flair for this subreddit.")
        receipt = sub.submit(
            metadata["title"],
            video={"media": PostMedia(str(media)), "thumbnail": PostMedia(str(cover))},
            selftext=metadata.get("description") or None,
            flair_id=flair,
            timeout=60,
            resubmit=False,
        )
        if (
            not receipt
            or not getattr(receipt, "id", None)
            or not re.fullmatch(r"[A-Za-z0-9]+", str(receipt.id))
        ):
            raise HTTPException(
                409, "Check Reddit before retrying. The submission receipt is missing."
            )
        return {
            "status": "published",
            "id": str(receipt.id),
            "url": "https://www.reddit.com/comments/" + str(receipt.id) + "/",
        }
