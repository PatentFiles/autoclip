from __future__ import annotations

import hashlib
import time
from base64 import urlsafe_b64encode
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from autoclip.api import google, google_media
from fastapi import HTTPException


def test_real_loopback_pkce_state_and_profile(monkeypatch):
    client = google.DesktopClient(
        client_id="123.apps.googleusercontent.com", client_secret="secret"
    )
    monkeypatch.setattr(google, "_client", lambda: client)
    monkeypatch.setattr(google, "_profile", lambda profile: None)
    exchanged = []

    def exchange(*args):
        exchanged.append(args)
        return "linked-account"

    monkeypatch.setattr(google, "_finish", exchange)
    start = google.begin("artist-a", "drive", pick=True)
    args = parse_qs(urlsplit(start["url"]).query)
    redirect = args["redirect_uri"][0]
    assert args["trigger_onepick"] == ["true"]
    assert args["code_challenge_method"] == ["S256"]
    assert (
        httpx.get(redirect, params={"state": "wrong", "code": "fake"}, trust_env=False).status_code
        == 400
    )
    assert google.progress("artist-a", start["attempt_id"])["status"] == "pending"
    result = httpx.get(
        redirect,
        params={"state": args["state"][0], "code": "test", "picked_file_ids": "B,A,B"},
        trust_env=False,
    )
    assert result.is_success
    assert 'href="http://127.0.0.1:8000/drive?account=linked-account"' in result.text
    assert len(exchanged) == 1
    profile, service, verifier, callback, code, selected, remote = exchanged[0]
    assert selected == ("B", "A") and remote is None
    digest = urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    assert (profile, service, callback, code, digest) == (
        "artist-a",
        "drive",
        redirect,
        "test",
        args["code_challenge"][0],
    )
    assert google.progress("artist-a", start["attempt_id"]) == {
        "status": "connected",
        "detail": "",
        "connection_id": "linked-account",
        "picked_count": 2,
    }
    with pytest.raises(HTTPException, match="expired"):
        google.progress("artist-b", start["attempt_id"])


def test_reconnect_is_scoped_and_secret_is_not_in_sqlite(monkeypatch, initialised_db, fake_keyring):
    monkeypatch.setattr(google, "_profile", lambda _: None)
    monkeypatch.setattr(google, "_vault", lambda: fake_keyring)
    google.configure(
        google.DesktopClient(client_id="123.apps.googleusercontent.com", client_secret="abc")
    )
    monkeypatch.setattr(
        google,
        "_token_request",
        lambda _: {
            "access_token": "access-token",
            "refresh_token": "refresh-token",
            "scope": google.SCOPES["drive"][0],
        },
    )
    monkeypatch.setattr(
        google_media,
        "http_client",
        lambda _: httpx.Client(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200, json={"user": {"permissionId": "p1", "displayName": "Artist"}}
                )
            )
        ),
    )
    for profile in ("alpha", "alpha", "beta"):
        google._finish(profile, "drive", "verify", "http://127.0.0.1/", "code")
    (account,) = google.list_connections("alpha")
    (other,) = google.list_connections("beta")
    assert account["id"] != other["id"]
    assert google._secret("get", account["id"]) == "refresh-token"
    with google._db() as conn:
        assert "refresh-token" not in "\n".join(conn.iterdump())
    with pytest.raises(HTTPException, match="missing"):
        google.disconnect("beta", account["id"])
    google.disconnect("alpha", account["id"])
    assert google.list_connections("alpha") == []
    assert google._secret("get", other["id"]) == "refresh-token"


def test_resumable_transfer_recovers_partial_write(monkeypatch, tmp_path):
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"123456")
    seen = []
    monkeypatch.setattr(google_media, "CHUNK", 4)
    monkeypatch.setattr(time, "sleep", lambda _: None)

    def responder(request):
        seen.append((request.method, request.headers.get("content-range"), request.content))
        if len(seen) == 1:
            return httpx.Response(
                200, headers={"Location": "https://upload.googleapis.com/same-session"}
            )
        if len(seen) == 2:
            raise httpx.ReadTimeout("test: response lost", request=request)
        if len(seen) == 3:
            return httpx.Response(308, headers={"Range": "bytes=0-1"})
        return httpx.Response(200, json={"id": "uploaded"})

    with httpx.Client(transport=httpx.MockTransport(responder)) as http:
        result = google_media.archive(http, media, {"title": "Two voices"})
    assert result["id"] == "uploaded"
    assert [item[0] for item in seen] == ["POST", "PUT", "PUT", "PUT"]
    assert seen[2:] == [("PUT", "bytes */6", b""), ("PUT", "bytes 2-5/6", b"3456")]


def test_successful_video_survives_cover_error(monkeypatch, tmp_path):
    monkeypatch.setattr(
        google_media, "_upload", lambda *args: {"id": "ok", "status": {"privacyStatus": "private"}}
    )

    def still_processing(*args):
        raise HTTPException(409, "Retry the cover after processing.")

    monkeypatch.setattr(google_media, "attach_cover", still_processing)
    result = google_media.publish_video(
        None, tmp_path / "clip", {"title": "Real voices", "privacy": "public"}, tmp_path / "cover"
    )
    assert result["id"] == "ok"
    assert "private" in result["warning"] and "Retry the cover" in result["warning"]


def test_video_metadata_limits_are_bytes_and_audience_is_explicit():
    body = google_media._video_body({"title": "Artist & guest"})
    assert body["status"] == {"privacyStatus": "private"}
    assert (
        google_media._video_body({"title": "A", "made_for_kids": False})["status"][
            "selfDeclaredMadeForKids"
        ]
        is False
    )
    with pytest.raises(HTTPException, match="UTF-8"):
        google_media._video_body({"title": "A", "description": "界" * 1700})


def test_reject_upload_session_outside_google():
    with pytest.raises(HTTPException, match="invalid"):
        google_media._location(
            httpx.Response(200, headers={"Location": "https://googleapis.com.invalid/upload"})
        )


def test_drive_pagination_and_cover_submission(monkeypatch, tmp_path):
    image = tmp_path / "cover.jpg"
    image.write_bytes(b"jpeg")
    calls = []

    def reply(request):
        calls.append(request)
        if request.url.path.endswith("files"):
            assert request.url.params["pageToken"] == "next"
            return httpx.Response(200, json={"files": [{"id": "1", "name": "A"}]})
        if request.url.path.endswith("videos"):
            return httpx.Response(
                200, json={"items": [{"processingDetails": {"processingStatus": "succeeded"}}]}
            )
        assert request.url.path.endswith("/thumbnails/set")
        assert request.content == b"jpeg"
        return httpx.Response(200, json={"items": []})

    with httpx.Client(transport=httpx.MockTransport(reply)) as http:
        assert google_media.drive_files(http, "next")["files"][0]["id"] == "1"
        google_media.attach_cover(http, "video", image)
    assert len(calls) == 3


def test_drive_picks_survive_reconnect_and_account_mismatch(
    monkeypatch, initialised_db, fake_keyring
):
    monkeypatch.setattr(google, "_profile", lambda _: None)
    monkeypatch.setattr(google, "_vault", lambda: fake_keyring)
    google.configure(
        google.DesktopClient(client_id="123.apps.googleusercontent.com", client_secret="abc")
    )
    account = "first-account"
    token = {
        "access_token": "access",
        "refresh_token": "refresh",
        "scope": google.SCOPES["drive"][0],
    }
    monkeypatch.setattr(google, "_token_request", lambda _: token)
    monkeypatch.setattr(
        google_media,
        "http_client",
        lambda _: httpx.Client(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200,
                    json={"user": {"permissionId": account, "emailAddress": "artist@example.com"}},
                )
            )
        ),
    )
    linked = google._finish("artist", "drive", "v", "callback", "code")
    token.pop("refresh_token")  # Previously connected Drive grants can return only an access token.
    assert google._finish("artist", "drive", "v", "callback", "code", ("A", "B"), account) == linked
    assert google._finish("artist", "drive", "v", "callback", "code", ("B", "C"), account) == linked
    account = "different-account"
    with pytest.raises(HTTPException, match="differs"):
        google._finish("artist", "drive", "v", "callback", "code", ("X",), "first-account")
    with google._db() as db:
        assert [
            r[0]
            for r in db.execute(
                "SELECT file_id FROM google_drive_picks "
                "WHERE connection_id=? ORDER BY selection DESC",
                (linked,),
            )
        ] == ["B", "C", "A"]
    google.disconnect("artist", linked)
    with google._db() as db:
        assert db.execute("SELECT count(*) FROM google_drive_picks").fetchone()[0] == 0


def test_drive_library_prioritizes_picks_backfills_older_grants_and_pages(monkeypatch):
    monkeypatch.setattr(google_media, "PICK_PAGE", 2)

    def video(key):
        return {"id": key, "name": f"{key}.mp4", "mimeType": "video/mp4"}

    def respond(request):
        if request.url.path.endswith("/files"):
            assert request.url.params["supportsAllDrives"] == "true"
            assert request.url.params["includeItemsFromAllDrives"] == "true"
            if request.url.params.get("pageToken") == "next":
                return httpx.Response(200, json={"files": [video("B"), video("old2")]})
            return httpx.Response(
                200, json={"files": [video("A"), video("old1")], "nextPageToken": "next"}
            )
        key = request.url.path.split("/")[-1]
        if key in ("revoked", "quota"):
            reason = "insufficientFilePermissions" if key == "revoked" else "rateLimitExceeded"
            return httpx.Response(403, json={"error": {"errors": [{"reason": reason}]}})
        assert key in ("B", "removed")
        return httpx.Response(404 if key == "removed" else 200, json=video(key))

    selected = [(7, "A"), (4, "B"), (2, "revoked"), (1, "removed")]
    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        first = google_media.drive_library(http, selected, "")
        second = google_media.drive_library(http, selected, first["next_page_token"])
        third = google_media.drive_library(http, selected, second["next_page_token"])
        assert [i["id"] for page in (first, second, third) for i in page["files"]] == [
            "A",
            "B",
            "old1",
            "old2",
        ]
        assert all(i["picked"] for i in first["files"])
        assert third["next_page_token"] is None
        with pytest.raises(HTTPException, match="rateLimitExceeded"):
            google_media.drive_library(http, [(12, "quota")], "")
        assert [f["id"] for f in google_media.drive_library(http, [], "")["files"]] == ["A", "old1"]


def test_picker_return_url_is_loopback_and_uses_the_ui_port():
    from starlette.requests import Request

    def make(origin):
        return Request(
            {
                "type": "http",
                "headers": [(b"origin", origin)],
                "server": ("127.0.0.1", 8020),
                "scheme": "http",
                "path": "/",
                "query_string": b"",
            }
        )

    assert (
        google._return_url(make(b"http://localhost:5180"), "/drive")
        == "http://localhost:5180/drive"
    )
    assert (
        google._return_url(make(b"https://example.com"), "/drive") == "http://127.0.0.1:8000/drive"
    )
