from datetime import UTC, datetime

import pytest
from autoclip.api import deliveries, google, rewards, social
from autoclip.api.publishing import Draft
from autoclip.db import store
from autoclip.db.models import Clip, Export, Job, Source
from fastapi import HTTPException


def test_reward_release_and_local_receipt(initialised_db, tmp_path, monkeypatch):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"fixture")
    store.create_source(Source("source", "upload", str(video)))
    store.create_job(Job("project", "source", status="done"))
    store.replace_clips("project", [Clip(k, "project", 0, 10, title=k) for k in ("one", "two")])
    for cid in ("one", "two"):
        store.create_export(Export("ex-" + cid, cid, str(video)))
    monkeypatch.setattr(
        google,
        "list_connections",
        lambda _: [
            {"id": "account", "service": "youtube", "label": "Test", "remote_id": "channel"}
        ],
    )
    monkeypatch.setattr(social, "bound_channels", lambda _: [])
    target = "default:google:account"
    brief = rewards.Brief(
        name="Authorized campaign",
        url="https://contentrewards.com/c/brief",
        platforms=["youtube"],
        approval=True,
    )
    cid = rewards.create_campaign("default", brief)["id"]
    draft = Draft(
        ids=["one", "two"],
        exports={"one": "ex-one", "two": "ex-two"},
        assignments={"one": [target], "two": [target]},
        options={target: {"privacy": "public", "made_for_kids": False}},
        timezone="UTC",
        immediate=True,
        first=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S"),
        reward_id=cid,
    )
    with pytest.raises(HTTPException, match="draft approval"):
        deliveries.preview("default", draft)
    draft.reward_approvals = [f"{cid}/ex-{k}/{target}" for k in ("one", "two")]
    plan = deliveries.preview("default", draft)
    assert len({r["due"] for r in plan["deliveries"]}) == 1
    body = deliveries.Schedule(draft=draft, digest=plan["digest"])
    assert deliveries.schedule("default", body)["added"] == 2
    assert deliveries.schedule("default", body)["added"] == 0
    posts = rewards.list_posts("default")
    assert len(posts) == 2
    direct_url = "https://www.youtube.com/watch?v=abcdefgh123"
    payload = rewards.Submission(url=direct_url)
    with pytest.raises(HTTPException, match="Publish"):
        rewards.submitted("default", posts[0]["id"], payload)
    monkeypatch.setattr(
        google,
        "deliver",
        lambda *args: {"id": "abcdefgh123", "url": "https://youtu.be/abcdefgh123"},
    )
    assert deliveries.run_one() and deliveries.run_one()
    items = rewards.list_posts("default")
    assert all(r["post_url"] == direct_url for r in items)
    assert rewards.submitted("default", items[0]["id"], payload)["recorded"]
    assert rewards.submitted("default", items[0]["id"], payload)["recorded"]
    with pytest.raises(HTTPException, match="already recorded"):
        rewards.submitted("default", items[1]["id"], payload)
    assert rewards.list_posts("default")[0]["recorded_at"]


def test_campaign_scope_and_public_links(initialised_db):
    from autoclip.api import studio

    other = studio.create_profile(studio.Identity(name="Second"))["id"]
    brief = rewards.Brief(
        name="Launch", url="https://app.clipster.gg/campaigns/launch", platforms=["x"]
    )
    cid = rewards.create_campaign("default", brief)["id"]
    with pytest.raises(HTTPException, match="profile"):
        rewards.get_campaign(other, cid)
    assert (
        rewards.post_link("x", "https://twitter.com/name/status/123?utm_source=x")
        == "https://x.com/name/status/123"
    )
    with pytest.raises(HTTPException):
        rewards.post_link("instagram", "https://www.instagram.com/account/")
    with pytest.raises(HTTPException):
        rewards.post_link("youtube", "https://youtu.be.example/abcdefgh123")
    with pytest.raises(HTTPException):
        rewards.create_campaign(
            "default", brief.model_copy(update={"url": "https://user:pass@clipster.gg/anything"})
        )


def test_explicit_cloud_copy_and_old_draft(initialised_db, tmp_path, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from autoclip import providers
    from autoclip.api import publishing

    file = tmp_path / "source.mp4"
    file.touch()
    store.create_source(Source("source", "upload", str(file)))
    store.create_job(Job("project", "source", status="done"))
    store.replace_clips("project", [Clip("clip", "project", 0, 10, title="Example")])
    monkeypatch.setattr(publishing, "clip_words", AsyncMock(return_value=[]))
    adapter = AsyncMock()
    adapter.generate_json.return_value = {
        "title": "On stage",
        "description": "Opening the set.",
        "tags": ["opening"],
    }
    chosen = []
    monkeypatch.setattr(
        providers, "build_provider", lambda name, settings: chosen.append(name) or adapter
    )
    out = asyncio.run(publishing.metadata("clip", publishing.MetadataRequest(provider="openai")))
    assert out.title == "On stage" and chosen == ["openai"]
    assert publishing.MetadataRequest().provider == "ollama"
    assert publishing.Draft.model_validate({}).reward_id == ""
