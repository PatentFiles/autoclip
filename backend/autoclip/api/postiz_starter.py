"""Create an isolated self-host starter from the pinned, vendored upstream Compose files."""

from __future__ import annotations

import io
import re
import secrets
import zipfile
from pathlib import Path

ASSETS = Path(__file__).resolve().parents[1] / "assets/postiz"
IMAGE = (
    "ghcr.io/gitroomhq/postiz-app:v2.26.1@"
    "sha256:7db231e7a04a0ec8a39b37c1d38cfad70d73fee746148cbbecd86d235657ecdf"
)
PROVIDERS = (
    "X_API_KEY",
    "X_API_SECRET",
    "REDDIT_CLIENT_ID",
    "REDDIT_CLIENT_SECRET",
    "THREADS_APP_ID",
    "THREADS_APP_SECRET",
    "FACEBOOK_APP_ID",
    "FACEBOOK_APP_SECRET",
    "TIKTOK_CLIENT_ID",
    "TIKTOK_CLIENT_SECRET",
)

README = """AutoClip | Local publishing workspace

1. Install and start Docker Desktop on Windows or macOS. Extract this ZIP to a permanent folder.
2. In that folder run Start-Windows.cmd, or on macOS run 'sh Start-macOS.command' in Terminal.
   The first start downloads Postiz and its database and workflow services.
3. Open http://localhost:4007 and create your workspace. In .env set DISABLE_REGISTRATION=true,
   then run the same starter again. Keep this copy of .env and back up your Docker volumes.
4. Set the developer credentials in .env for the networks you want. Follow the individual guides at
   https://docs.postiz.com/self-host/providers/overview for exact callback URLs, app review,
   scopes and platform access.
   X, Reddit, TikTok and Threads require their respective developer applications or approved
   access.
   Use production HTTPS for providers requiring public callbacks or a publicly fetchable media URL.
   Set POSTIZ_PUBLIC_URL to your HTTPS address (no trailing slash) and configure a trusted HTTPS
   reverse proxy forwarding to 127.0.0.1:4007. Register the provider's exact callback URL for
   that host.
   Access charges and app approval are controlled by each network. Keep provider secrets on this
   host.
5. Restart the services after editing .env. Open Postiz, add the social channels, then open its
   Settings > Developers > Access to create or copy an API key. In AutoClip, Profiles &
   connections >
   Self-hosted publishing, paste it beside http://localhost:4007/api/public/v1 and save.
   If the workspace is on another computer use its HTTPS public API URL.
6. In AutoClip, bind only the intended workspace channels to each artist profile. Choose a finished
   clip in Upload queue, select a destination, preview, and schedule. The computer running AutoClip
   and its publishing worker must stay awake until the transfer. Postiz may still process the
   upload.

This starter can also serve a team from one operator-managed HTTPS server. The operator owns its
developer apps; each artist authorizes their channels. Share the service URL with collaborators.
Keep .env, API keys, and your database backups private. For an existing Postiz install, use its
existing key and URL instead of launching a second stack. To stop this stack, run 'docker compose
   stop'.
Do not delete Docker volumes when updating. Source and licensing details are in LICENSE and
   UPSTREAM.txt.
"""


def generate():
    source = (ASSETS / "docker-compose.yaml").read_text(encoding="utf-8")

    def secret_ref(key):
        return "${" + key + ":?Set " + key + " in .env}"

    compose = (
        source.replace("ghcr.io/gitroomhq/postiz-app:latest", IMAGE)
        .replace("http://localhost:4007", "${POSTIZ_PUBLIC_URL:-http://localhost:4007}")
        .replace('"4007:5000"', '"127.0.0.1:4007:5000"')
        .replace(
            "random string that is unique to every install - just type random characters here!",
            secret_ref("JWT_SECRET"),
        )
        .replace("postiz-password", secret_ref("DB_PASSWORD"))
        .replace(
            "POSTGRES_PASSWORD: temporal", "POSTGRES_PASSWORD: " + secret_ref("TEMPORAL_PASSWORD")
        )
        .replace("POSTGRES_PWD=temporal", "POSTGRES_PWD=" + secret_ref("TEMPORAL_PASSWORD"))
        .replace(
            "DISABLE_REGISTRATION: 'false'",
            "DISABLE_REGISTRATION: '${DISABLE_REGISTRATION:-false}'",
        )
    )
    for key in PROVIDERS:
        compose = re.sub(r"(?m)^(      " + key + "): ''$", r"\1: '${" + key + ":-}'", compose)
    env = (
        "POSTIZ_PUBLIC_URL=http://localhost:4007\nDISABLE_REGISTRATION=false\n"
        + "".join(
            k + "=" + secrets.token_urlsafe(40) + "\n"
            for k in ("JWT_SECRET", "DB_PASSWORD", "TEMPORAL_PASSWORD")
        )
        + "".join(k + "=\n" for k in PROVIDERS)
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("docker-compose.yaml", compose)
        z.writestr(
            "dynamicconfig/development-sql.yaml", (ASSETS / "development-sql.yaml").read_bytes()
        )
        z.writestr("LICENSE", (ASSETS / "LICENSE").read_bytes())
        z.writestr(
            "UPSTREAM.txt",
            "github.com/gitroomhq/postiz-docker-compose at "
            "dd4969e5e694cd009619a0d53cff14c21104580b\n"
            "Compose modified for loopback binding and local configuration.\n",
        )
        z.writestr(".env", env)
        z.writestr("README.txt", README)
        z.writestr(
            "Start-Windows.cmd",
            '@echo off\r\ncd /d "%~dp0"\r\ndocker compose up -d\r\nif errorlevel 1 pause\r\n',
        )
        z.writestr(
            "Start-macOS.command",
            '#!/bin/sh\nset -eu\ncd "$(dirname "$0")"\nexec docker compose up -d\n',
        )
    return buf.getvalue()
