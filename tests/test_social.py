"""Exercise real connector requests through an in-memory HTTP transport."""

import httpx
import pytest
from autoclip import postiz
from autoclip.api import social
from fastapi import HTTPException


@pytest.fixture
def remote(monkeypatch, fake_keyring):
    monkeypatch.setattr(social, "keyring", fake_keyring)
    channels = [
        {"id": p, "name": p, "identifier": p, "disabled": False, "profile": p}
        for p in postiz.PLATFORMS
    ]
    events = []
    state = {"posts": [], "unconfirmed": False}

    def handle(req):
        import json

        events.append((req.method, req.url.path))
        assert req.headers["Authorization"] == "test-key"
        path = req.url.path.rsplit("/", 1)[-1]
        if "/integration-trigger/" in req.url.path:
            return httpx.Response(
                200,
                json={
                    "output": {
                        "allow": ["media"],
                        "is_flair_required": True,
                        "flairs": [{"id": "abc", "name": "Music"}],
                    }
                },
            )
        if path == "integrations":
            return httpx.Response(200, json=channels)
        if path == "upload":
            assert b'name="file"' in req.content
            return httpx.Response(200, json={"id": "media", "path": "https://media.test/clip"})
        if path == "posts" and req.method == "GET":
            return httpx.Response(200, json={"posts": state["posts"]})
        if path == "posts":
            data = json.loads(req.content)
            if state["unconfirmed"]:
                return httpx.Response(202, json=[])
            post = data["posts"][0]
            saved = {"id": f"p{len(state['posts']) + 1}", "state": "QUEUE", **post}
            state["posts"].append(saved)
            return httpx.Response(
                201, json=[{"postId": saved["id"], "integration": post["integration"]["id"]}]
            )
        if path == "x":
            return httpx.Response(200, json={"url": "https://x.com/i/oauth2/authorize?state=test"})
        raise AssertionError(f"Unexpected call {path}")

    monkeypatch.setattr(
        postiz,
        "client",
        lambda base, key: httpx.Client(
            base_url=base + "/",
            headers={"Authorization": key},
            transport=httpx.MockTransport(handle),
        ),
    )
    social.configure("artist", social.GatewayConfig(api_key="test-key"))
    social.bind_channels("artist", social.Channels(channel_ids=["x", "reddit", "tiktok"]))
    return state, events


def test_profile_bindings_and_keychain(remote, fake_keyring):
    _, events = remote
    assert "test-key" in fake_keyring.store.values()
    assert "test-key" not in str(social.configuration("artist"))
    assert not social.configuration("other")["configured"]
    assert {c["id"] for c in social.bound_channels("artist")} == {"x", "reddit", "tiktok"}
    assert social.connect_channel("artist", "x")["url"].startswith("https://x.com/")
    with pytest.raises(HTTPException):
        social.bind_channels("artist", social.Channels(channel_ids=["nonexistent"]))
    assert len(social.bound_channels("artist")) == 3
    before = list(events)
    with pytest.raises(HTTPException):
        social.publish("artist", "instagram", "file.mp4", {"title": "Clip"}, {})
    assert events == before
    social.forget("artist")
    assert not fake_keyring.store and not social.bound_channels("artist")


def test_publish_cache_and_status(remote, tmp_path):
    state, events = remote
    clip = tmp_path / "final.mp4"
    clip.write_bytes(b"export")
    meta = {"title": "A real title", "description": "A real caption @artist"}
    receipt = social.publish("artist", "x", clip, meta, {})
    assert receipt == {"id": "p1", "status": "submitted"}
    assert social.receipt_status("artist", "p1")["status"] == "scheduled"
    saved = state["posts"][0]
    assert saved["value"][0]["content"] == meta["description"]
    assert saved["settings"]["who_can_reply_post"] == "everyone"
    saved.update(state="PUBLISHED", releaseURL="https://x.com/artist/status/1")
    assert social.receipt_status("artist", "p1")["url"] == saved["releaseURL"]
    receipt = social.publish("artist", "tiktok", clip, meta, {"tiktok_mode": "inbox"})
    assert receipt["status"] == "submitted"
    assert len([e for e in events if e[-1].endswith("/upload")]) == 1
    state["posts"][1]["state"] = "PUBLISHED"
    state["posts"][1]["settings"] = '{"content_posting_method":"UPLOAD"}'
    assert social.receipt_status("artist", "p2")["status"] == "delivered_to_inbox"
    clip.write_bytes(b"new cut")
    receipt = social.publish("artist", "tiktok", clip, meta, {"tiktok_mode": "review"})
    assert receipt["status"] == "draft"
    assert len([e for e in events if e[-1].endswith("/upload")]) == 2


def test_reddit_requires_thumbnail(remote, tmp_path):
    state, events = remote
    clip, cover = tmp_path / "clip.mp4", tmp_path / "frame.jpg"
    clip.write_bytes(b"mp4")
    before = list(events)
    with pytest.raises(HTTPException):
        social.publish("artist", "reddit", clip, {"title": "Artist"}, {"subreddit": "videos"})
    assert events == before
    cover.write_bytes(b"jpg")
    options = {"subreddit": "r/videos", "flair_id": "abc", "flair_name": "Music"}
    social.publish("artist", "reddit", clip, {"title": "Artist"}, options, thumbnail=cover)
    sent = state["posts"][0]
    forum = sent["settings"]["subreddit"][0]["value"]
    assert forum["type"] == "media"
    assert forum["subreddit"] == "videos" and forum["flair"]["id"] == "abc"
    assert sent["value"][0]["image"][0]["thumbnail"].startswith("https://")


def test_missing_receipt_never_claims_success(remote, tmp_path):
    state, events = remote
    state["unconfirmed"] = True
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"mp4")
    with pytest.raises(HTTPException, match="unconfirmed"):
        social.publish("artist", "x", clip, {"title": "Clip"}, {})
    assert len([e for e in events if e == ("POST", "/api/public/v1/posts")]) == 1


@pytest.mark.parametrize(
    "base",
    [
        "http://example.com/api/public/v1",
        "https://user:secret@example.com/api/public/v1",
        "https://postiz.example/api/public/v1?api_key=secret",
    ],
)
def test_gateway_address_validation(base):
    with pytest.raises(HTTPException):
        postiz.api_url(base)


def test_artist_invites_are_opt_in():
    settings = postiz.post_settings("instagram", "Clip", {"collaborators": ["@artist", "artist"]})
    assert settings["collaborators"] == [{"label": "artist"}]
    with pytest.raises(HTTPException):
        postiz.post_settings("tiktok", "Clip", {})


def test_reuse_workspace_without_copying_artist_accounts(remote, fake_keyring):
    social.reuse_workspace("collaborator", "artist")
    assert social.configuration("collaborator")["configured"]
    assert not social.bound_channels("collaborator")
    assert len(fake_keyring.store) == 2
    with pytest.raises(HTTPException):
        social.reuse_workspace("artist", "collaborator")
    social.forget("artist")
    assert social.available_channels("collaborator")["channels"]


def test_community_requires_matching_flair_before_upload(remote, tmp_path):
    _, events = remote
    clip, cover = tmp_path / "clip.mp4", tmp_path / "frame.jpg"
    clip.write_bytes(b"mp4")
    cover.write_bytes(b"jpg")
    with pytest.raises(HTTPException, match="flair"):
        social.publish(
            "artist", "reddit", clip, {"title": "Artist"}, {"subreddit": "videos"}, thumbnail=cover
        )
    assert not any(path.endswith("/upload") for method, path in events)


@pytest.mark.parametrize(
    "method,visibility,status",
    [
        (None, None, "unknown"),
        ("UPLOAD", "SELF_ONLY", "delivered_to_inbox"),
        ("DIRECT_POST", "SELF_ONLY", "published_visibility_unconfirmed"),
        ("DIRECT_POST", "PUBLIC_TO_EVERYONE", "published"),
    ],
)
def test_tiktok_handoff_uses_confirmed_method_and_visibility(
    remote, tmp_path, method, visibility, status
):
    state, _ = remote
    clip = tmp_path / "video.mp4"
    clip.write_bytes(b"local")
    receipt = social.publish(
        "artist", "tiktok", clip, {"title": "T", "description": "D"}, {"tiktok_mode": "review"}
    )
    match = state["posts"][0]
    link = "https://www.tiktok.com/@artist/video/123"
    match.update(
        state="PUBLISHED",
        releaseURL=link,
        settings={"content_posting_method": method, "privacy_level": visibility},
    )
    check = social.receipt_status("artist", receipt["id"])
    assert check["status"] == status
    assert ("url" in check) == (status == "published")
