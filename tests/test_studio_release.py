from datetime import UTC, datetime

import pytest
from autoclip import db
from autoclip.api import deliveries, google, media_art, social, studio
from autoclip.api.platform_copy import compose
from autoclip.api.publishing import Draft
from autoclip.app import create_app
from autoclip.db import store
from autoclip.db.models import Clip, Export, Job, Source
from fastapi import HTTPException
from fastapi.testclient import TestClient


@pytest.fixture
def clip(tmp_path, initialised_db):
    file = tmp_path / "fixture.mp4"
    file.write_bytes(b"local-only adapter test")
    store.create_source(Source("source", "upload", str(file)))
    store.create_job(Job("project", "source", status="done"))
    store.replace_clips("project", [Clip("clip", "project", 0, 10, title="New single")])
    store.create_export(Export("render", "clip", str(file)))
    return file


def test_upgrade_keeps_old_draft(tmp_path):
    conn = db.connect(tmp_path / "old.sqlite")
    from autoclip.db.schema import MIGRATIONS, migrate

    for m in MIGRATIONS[:3]:
        m(conn)
    conn.execute("PRAGMA user_version=3")
    conn.execute("INSERT INTO publishing_draft VALUES(1,?)", ('{"ids":["legacy"]}',))
    conn.commit()
    migrate(conn)
    migrate(conn)
    assert (
        conn.execute("SELECT payload FROM studio_drafts WHERE profile_id='default'").fetchone()[0]
        == '{"ids":["legacy"]}'
    )
    conn.close()


def test_profile_isolation_and_origin(initialised_db, monkeypatch):
    monkeypatch.setenv("AUTOCLIP_NO_WORKER", "1")
    with TestClient(create_app(), base_url="http://localhost:8000") as client:
        assert (
            client.get(
                "/api/studio/profiles", headers={"Origin": "https://elsewhere.example"}
            ).status_code
            == 403
        )
        assert (
            client.get("/api/studio/profiles", headers={"Host": "elsewhere.example"}).status_code
            == 403
        )
        p = client.post("/api/studio/profiles", json={"name": "Spice 1"}).json()["id"]
        client.put("/api/publishing-draft?profile_id=default", json={"campaign": "Brit"})
        assert client.post(f"/api/studio/profiles/{p}/activate").status_code == 200
        assert client.get("/api/publishing-draft").json()["campaign"] == ""
        assert client.get("/api/publishing-draft?profile_id=default").json()["campaign"] == "Brit"


def test_plain_copy_retains_unicode_credits_and_caps():
    artist = {"name": "Zoë", "handles": {"x": "Zoe"}, "hashtags": "#Night"}
    result = compose("x", "🔥 **First take**", "界" * 200, [], "#Night #Live", [artist])
    assert result["title"] == "First take" and "@Zoe" in result["description"]
    assert result["description"].count("#Night") == 1
    assert len(result["description"].encode("utf-8")) > len(result["description"])
    assert sum(2 if ord(c) > 0x10FF else 1 for c in result["description"]) <= 280
    assert (
        "With Zoë"
        in compose("youtube", "Zoë live", "At rehearsal", ["Zoë"], "", [artist])["description"]
    )
    assert "#" not in compose("reddit", "Zoë", "Video", [], "#test", [artist])["description"]


def test_collaboration_preview_to_receipt(clip, monkeypatch):
    owner = studio.edit_profile(
        "default", studio.Identity(name="Brit", handles={"youtube": "brit"}, hashtags="#Release")
    )
    partner = studio.create_profile(
        studio.Identity(name="Spice 1", handles={"youtube": "spice1"}, hashtags="#release")
    )
    monkeypatch.setattr(
        google,
        "list_connections",
        lambda pid: (
            [{"id": "yt", "service": "youtube", "label": "Brit's channel", "remote_id": "UC1"}]
            if pid == owner["id"]
            else []
        ),
    )
    monkeypatch.setattr(
        social,
        "bound_channels",
        lambda pid: (
            [{"id": "chan", "name": "Spice X", "platform": "x"}] if pid == partner["id"] else []
        ),
    )
    target = "default:google:yt"
    target2 = partner["id"] + ":postiz:chan"
    draft = Draft(
        ids=["clip"],
        exports={"clip": "render"},
        first=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M"),
        timezone="UTC",
        options={target: {"privacy": "private", "made_for_kids": False}},
        assignments={"clip": [target, target2]},
        guests={"clip": [{"name": "Guest", "handles": {"youtube": "guestartist"}}]},
        collaborators=[partner["id"]],
    )
    plan = deliveries.preview("default", draft)
    assert len(plan["deliveries"]) == 2
    yt = plan["deliveries"][0]["metadata"]
    assert yt["description"].endswith("With @brit, @spice1, @guestartist\n\n#Release")
    assert yt["made_for_kids"] is False
    schedule = deliveries.Schedule(draft=draft, digest=plan["digest"])
    assert deliveries.schedule("default", schedule)["added"] == 2
    assert deliveries.schedule("default", schedule)["added"] == 0
    sent = []
    monkeypatch.setattr(
        google,
        "deliver",
        lambda *args: sent.append(args) or {"id": "video", "url": "https://example.org/video"},
    )
    monkeypatch.setattr(
        social,
        "publish",
        lambda *args, **opts: sent.append(args) or {"id": "post", "status": "submitted"},
    )
    assert deliveries.run_one() and deliveries.run_one() and not deliveries.run_one()
    assert len(sent) == 2 and sent[0][0:3] == ("default", "yt", clip)
    assert {r["status"] for r in deliveries.history("default")} == {"submitted", "uploaded"}
    assert not deliveries.history(partner["id"])


def test_cancel_and_stale_cover(clip, monkeypatch):
    monkeypatch.setattr(
        google,
        "list_connections",
        lambda pid: [{"id": "yt", "service": "youtube", "remote_id": "acct", "label": "YouTube"}],
    )
    monkeypatch.setattr(social, "bound_channels", lambda pid: [])
    target = "default:google:yt"
    draft = Draft(
        ids=["clip"],
        exports={"clip": "render"},
        # This test needs an already-due job. Adding a second before rounding
        # could select the next minute and leave run_one() correctly waiting.
        first=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M"),
        timezone="UTC",
        options={target: {"privacy": "private", "made_for_kids": False}},
        assignments={"clip": [target]},
    )
    cover = media_art._art_path(store.get_export("render"))
    cover.write_bytes(b"original")
    plan = deliveries.Schedule(draft=draft, digest=deliveries.preview("default", draft)["digest"])
    cover.write_bytes(b"updated")
    with pytest.raises(HTTPException, match="changed"):
        deliveries.schedule("default", plan)
    plan.digest = deliveries.preview("default", draft)["digest"]
    deliveries.schedule("default", plan)
    jid = deliveries.history("default")[0]["id"]
    deliveries.cancel("default", jid)
    assert not deliveries.run_one()
    assert deliveries.schedule("default", plan)["added"] == 1
    cover.write_bytes(b"updated again")
    monkeypatch.setattr(
        google, "deliver", lambda *args: pytest.fail("Should never send changed artwork")
    )
    assert deliveries.run_one()
    assert deliveries.history("default")[0]["status"] == "check_account"
