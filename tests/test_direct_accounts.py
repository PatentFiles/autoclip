"""Verify the file bytes and receipts sent by the desktop adapters without any real accounts."""

from __future__ import annotations

import base64
import hashlib
import io
import json
from contextlib import contextmanager
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

import httpx
import pytest
from autoclip.api import (
    direct,
    postiz_starter,
    studio,
)
from autoclip.api import (
    direct_platforms as transport,
)
from autoclip.api import (
    dropbox_storage as storage,
)
from fastapi import HTTPException


def test_reconnect_keeps_id_and_credentials_are_profile_scoped(
    initialised_db, fake_keyring, monkeypatch
):
    monkeypatch.setattr(direct.google, "_vault", lambda: fake_keyring)
    profile = studio.active_profile()
    other = studio.create_profile(studio.Identity(name="Elsewhere"))["id"]
    first = direct.link_account(profile, "bluesky", "did:a", "@one", {"refresh": "first"})
    again = direct.link_account(profile, "bluesky", "did:a", "@new", {"refresh": "rotated"})
    assert first["id"] == again["id"]
    listing = studio.destinations(profile)
    assert len(listing) == 1 and listing[0]["key"] == f"{profile}:direct:{first['id']}"
    assert (
        "rotated" not in str(listing) and direct._credentials(first["id"])["refresh"] == "rotated"
    )
    with pytest.raises(HTTPException, match="unavailable"):
        direct.disconnect(other, first["id"])
    direct.disconnect(profile, first["id"])
    assert studio.destinations(profile) == [] and not fake_keyring.store


def test_dropbox_pkce_profile_binding_and_replay(monkeypatch):
    monkeypatch.setattr(storage, "app_key", lambda: "dbx123")
    start = parse_qs(urlsplit(storage.begin("bob")["url"]).query)
    state = start["state"][0]
    verifier = storage._pending[state][2]
    assert start["code_challenge"] == [
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    ]

    def handle(req):
        data = parse_qs(req.content.decode())
        assert data["code_verifier"] == [verifier] and data["redirect_uri"] == [storage.CALLBACK]
        assert "client_secret" not in data
        return httpx.Response(200, json={"refresh_token": "private", "scope": storage.SCOPES})

    monkeypatch.setattr(
        transport, "http", lambda: httpx.Client(transport=httpx.MockTransport(handle))
    )

    @contextmanager
    def client(_):
        yield SimpleNamespace(
            users_get_current_account=lambda: SimpleNamespace(
                account_id="acc", email="dbx@sample.test"
            )
        )

    monkeypatch.setattr(storage, "client", client)
    result = storage.finish(state, "code", lambda *a: a)
    assert result[:4] == ("bob", "dropbox", "acc", "dbx@sample.test")
    with pytest.raises(HTTPException, match="expired"):
        storage.finish(state, "code", lambda *a: a)


def test_chunked_dropbox_archive_at_exact_and_partial_boundaries(monkeypatch, tmp_path):
    from unittest.mock import Mock

    monkeypatch.setattr(storage, "CHUNK", 3)
    for size in (3, 6, 8, 9):
        media = tmp_path / "clip.mp4"
        media.write_bytes(bytes(range(size)))
        dbx = Mock()
        dbx.files_upload_session_start.return_value.session_id = "session"
        for method in (dbx.files_upload, dbx.files_upload_session_finish):
            method.return_value = SimpleNamespace(id="id:archived", path_display="/test")
        assert storage.archive(dbx, media, "A/B", "profile", "export")["id"] == "id:archived"
        if size == 3:
            call = dbx.files_upload.call_args
            assert call.args[1] == "/AutoClip/profile/A_B-export.mp4"
            assert call.args[0] == media.read_bytes()
        else:
            chunks = [dbx.files_upload_session_start.call_args.args[0]]
            for call in dbx.files_upload_session_append_v2.call_args_list:
                assert call.args[1].offset == sum(map(len, chunks))
                chunks.append(call.args[0])
            tail, cursor, commit = dbx.files_upload_session_finish.call_args.args
            assert cursor.offset == sum(map(len, chunks)) and commit.mode.is_overwrite()
            assert b"".join([*chunks, tail]) == media.read_bytes()


@pytest.mark.parametrize("platform", ["facebook", "instagram"])
def test_meta_transfers_local_bytes_and_checks_publish_receipt(platform, tmp_path):
    media = tmp_path / "reel.mp4"
    media.write_bytes(b"local mp4")
    seen = []
    ig = platform == "instagram"

    def handle(r):
        seen.append((r.method, r.url.host, r.url.path))
        if r.url.host == "rupload.facebook.com":
            assert r.content == media.read_bytes() and r.headers["offset"] == "0"
            return httpx.Response(200, json={"success": True})
        if r.url.path.endswith("/123/media_publish"):
            assert parse_qs(r.content.decode())["creation_id"] == ["456"]
            return httpx.Response(200, json={"id": "789"})
        if r.url.path.endswith("/456"):
            return httpx.Response(200, json={"status_code": "FINISHED"})
        if r.url.path.endswith("/789"):
            return httpx.Response(
                200, json={"permalink": "https://www.instagram.com/reel/shortcode"}
            )
        fields = parse_qs(r.content.decode())
        if ig:
            assert fields["collaborators"] == ['["artist"]']
            return httpx.Response(200, json={"id": "456"})
        return httpx.Response(
            200,
            json={"video_id": "456"} if fields["upload_phase"] == ["start"] else {"success": True},
        )

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        r = transport.meta_publish(
            client,
            platform,
            "123",
            "token",
            media,
            {"description": "A", "title": "T"},
            {"collaborators": ["@artist"]},
        )
    assert r["status"] == ("published" if ig else "submitted") and len(seen) == (5 if ig else 3)


def test_bluesky_blob_before_post_with_byte_correct_facets(monkeypatch, tmp_path):
    source = tmp_path / "v.mp4"
    source.write_bytes(b"video")
    monkeypatch.setattr(transport, "probe", lambda _: SimpleNamespace(width=720, height=1280))
    did = "did:plc:abc"
    pds = "https://data.bsky.network"
    seen = []

    def handle(r):
        rpc = r.url.path.rsplit("/", 1)[-1]
        seen.append(rpc)
        if rpc.endswith("getServiceAuth"):
            assert r.url.params["aud"] == "did:web:data.bsky.network"
            return httpx.Response(200, json={"token": "service"})
        if rpc.endswith("uploadVideo"):
            assert r.content == b"video"
            return httpx.Response(409, json={"jobStatus": {"blob": {"ref": {"$link": "blob"}}}})
        if rpc.endswith("resolveHandle"):
            return httpx.Response(200, json={"did": "did:plc:artist"})
        post = json.loads(r.content)["record"]
        assert post["embed"]["aspectRatio"] == {"width": 720, "height": 1280}
        text = post["text"].encode()
        assert [
            text[f["index"]["byteStart"] : f["index"]["byteEnd"]].decode() for f in post["facets"]
        ] == ["@a.bsky.social", "#café"]
        return httpx.Response(200, json={"uri": "at://did:plc:abc/app.bsky.feed.post/1"})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        output = transport.bluesky_publish(
            client,
            {"did": did, "accessJwt": "test"},
            pds,
            source,
            {"description": "é @a.bsky.social #café"},
        )
    assert output["status"] == "published" and seen[-1] == "com.atproto.repo.createRecord"


def test_selfhost_kit_has_private_binding_pinned_image_and_unique_passwords():
    a = ZipFile(io.BytesIO(postiz_starter.generate()))
    b = ZipFile(io.BytesIO(postiz_starter.generate()))
    assert a.read(".env") != b.read(".env")
    compose = a.read("docker-compose.yaml").decode()
    assert "127.0.0.1:4007:5000" in compose and postiz_starter.IMAGE in compose
    assert "postiz-password" not in compose and "POSTGRES_PWD=temporal" not in compose
    for key in postiz_starter.PROVIDERS:
        assert ("$" + "{" + key + ":-}") in compose
    assert {
        "Start-Windows.cmd",
        "Start-macOS.command",
        "LICENSE",
        "dynamicconfig/development-sql.yaml",
    } <= set(a.namelist())


def test_long_credentials_rotate_without_exceeding_the_windows_secret_limit(
    monkeypatch, fake_keyring
):
    monkeypatch.setattr(direct.google, "_vault", lambda: fake_keyring)
    value = "token" * 1200
    direct._secret("save", "large", value)
    assert direct._secret("get", "large") == value
    assert all(len(v.encode("utf-16-le")) <= 2560 for v in fake_keyring.store.values())
    direct._secret("save", "large", "short")
    assert list(fake_keyring.store.values()) == ["short"]


def test_dropbox_import_to_durable_archive_queue(
    initialised_db, fake_keyring, tmp_path, monkeypatch
):
    import shutil
    import subprocess
    from datetime import UTC, datetime
    from pathlib import Path
    from unittest.mock import Mock

    from autoclip.api import deliveries, publishing
    from autoclip.db import store
    from autoclip.db.models import Clip, Export, Job
    from autoclip.pipeline.ffmpeg import ffmpeg_path
    from dropbox import files

    monkeypatch.setattr(direct.google, "_vault", lambda: fake_keyring)
    pid = studio.active_profile()
    source = tmp_path / "fixture.mp4"
    subprocess.run(
        [
            ffmpeg_path(),
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=s=64x64:d=1",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=1",
            "-c:v",
            "mpeg4",
            "-c:a",
            "aac",
            str(source),
        ],
        check=True,
    )
    now = datetime.now(UTC).replace(tzinfo=None)
    dbx = Mock()
    dbx.files_get_metadata.return_value = files.FileMetadata(
        name="Interview.mp4",
        id="id:abc",
        client_modified=now,
        server_modified=now,
        rev="123456789ab",
        size=source.stat().st_size,
    )
    dbx.files_list_folder.return_value = SimpleNamespace(
        entries=[dbx.files_get_metadata.return_value], has_more=False
    )
    dbx.files_download_to_file.side_effect = lambda dest, id, rev: shutil.copyfile(source, dest)
    dbx.files_upload.return_value = SimpleNamespace(
        id="id:archive", path_display="/AutoClip/default/ex.mp4"
    )

    @contextmanager
    def storage_client(creds):
        assert creds["refresh_token"] == "credential"
        yield dbx

    monkeypatch.setattr(storage, "client", storage_client)
    acct = direct.link_account(
        pid, "dropbox", "dbid:account", "artist@example.test", {"refresh_token": "credential"}
    )
    assert direct.list_files(pid, acct["id"])["entries"][0]["name"] == "Interview.mp4"
    original = direct.import_dropbox(pid, acct["id"], direct.Import(file_id="id:abc"))
    saved = store.get_source(original.id)
    assert Path(saved.path).read_bytes() == source.read_bytes() and saved.title == "Interview"
    store.create_job(Job("project", original.id, status="done"))
    store.replace_clips("project", [Clip("c", "project", 0, 1, title="Clip")])
    store.create_export(Export("e", "c", str(source)))
    key = studio.destinations(pid)[0]["key"]
    draft = publishing.Draft(
        ids=["c"],
        exports={"c": "e"},
        assignments={"c": [key]},
        first=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M"),
        timezone="UTC",
    )
    preview = deliveries.preview(pid, draft)
    plan = deliveries.Schedule(draft=draft, digest=preview["digest"])
    assert deliveries.schedule(pid, plan)["added"] == 1
    assert deliveries.schedule(pid, plan)["added"] == 0
    assert deliveries.run_one() and not deliveries.run_one()
    history = deliveries.history(pid)[0]
    assert (history["status"], history["remote_id"]) == ("archived", "id:archive")
    assert dbx.files_upload.call_args.args[0] == source.read_bytes()
