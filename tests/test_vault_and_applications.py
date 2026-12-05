import shutil
from datetime import UTC, datetime, timedelta

import pytest
from autoclip.api import applications as apps
from autoclip.api import deliveries, google, rewards, studio, vault
from autoclip.api.publishing import Draft
from autoclip.db import connection, store
from autoclip.db.models import Clip, Export, Job, Source
from fastapi import HTTPException


def make_video(path, seed, scale, starter):
    import cv2
    import numpy as np

    # Distinct moving patterns after a common short intro; both transcodes keep timing.
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10, (scale, scale))
    assert writer.isOpened()
    for i in range(50):
        rng = np.random.default_rng((starter if i < 8 else seed) * 100 + i // 5)
        im = rng.integers(0, 255, (8, 8, 3), dtype=np.uint8)
        im = cv2.resize(im, (scale, scale), interpolation=cv2.INTER_CUBIC)
        writer.write(im)
    writer.release()


def add_clip(cid, path):
    store.create_source(Source("src-" + cid, "upload", str(path), title=cid, duration_s=5))
    store.create_job(Job("job-" + cid, "src-" + cid, status="done"))
    store.replace_clips("job-" + cid, [Clip(cid, "job-" + cid, 0, 5, title=cid)])
    store.create_export(Export("ex-" + cid, cid, str(path)))


def test_real_vault_reencode_review_and_changed_media(initialised_db, tmp_path):
    original = tmp_path / "original.mp4"
    copy = tmp_path / "copy.mp4"
    variant = tmp_path / "variant.mp4"
    other = tmp_path / "other.mp4"
    make_video(original, 1, 160, 3)
    shutil.copyfile(original, copy)
    make_video(variant, 1, 240, 3)
    make_video(other, 4, 160, 3)
    for p in (original, copy, variant, other):
        add_clip(p.stem, p)
    from autoclip import paths

    key = str(paths.db_path())
    vault.scan(key)
    status = vault.duplicates()
    assert not status["error"] and status["unreadable"] == 0 and len(status["pairs"]) == 3, status
    assert all("other" not in (p["a"]["id"], p["b"]["id"]) for p in status["pairs"])
    exact = next(p for p in status["pairs"] if p["evidence"].startswith("Identical"))
    assert any("Similar picture" in p["evidence"] for p in status["pairs"])
    dest = {
        "clip_id": "copy",
        "destination_profile": "default",
        "connector": "google",
        "channel": "fixture",
    }
    with connection() as db:
        db.execute(
            "INSERT INTO studio_deliveries(id,profile_id,destination_profile,"
            "connector,channel,platform,label,export_id,due,payload,status)\n      "
            "      VALUES('delivery','default','default','google','fixture',"
            "'youtube','channel','ex-original','now',"
            '\'{"clip_id":"original"}\','
            "'uploaded')"
        )
        with pytest.raises(HTTPException, match="Duplicate review"):
            vault.check_monitor_destination(db, dest)
        vault.check_monitor_destination(db, {**dest, "channel": "separate"})
    vault.keep_both(exact["key"])
    vault.scan(key)
    with connection() as db:
        vault.check_monitor_destination(db, dest)
    assert vault.duplicates()["kept"] == 1 and len(vault.warnings(["copy"])) == 1
    vault.reset()
    assert len(vault.duplicates()["pairs"]) == 3
    make_video(copy, 5, 160, 3)
    vault.scan(key)
    assert len(vault.duplicates()["pairs"]) == 1
    with pytest.raises(HTTPException):
        vault.keep_both(exact["key"])


def test_campaign_workflow(initialised_db, tmp_path, monkeypatch):
    path = tmp_path / "video.mp4"
    path.write_bytes(b"fixture")
    add_clip("one", path)
    target = "default:google:account"
    dest = {
        "key": target,
        "connector": "google",
        "id": "account",
        "platform": "youtube",
        "label": "test",
        "profile_id": "default",
    }
    monkeypatch.setattr(studio, "destinations", lambda p: [dest])
    cid = rewards.create_campaign(
        "default",
        rewards.Brief(
            name="Brief",
            url="https://contentrewards.com/c/apply",
            platforms=["youtube"],
            application_required=True,
        ),
    )["id"]

    def set_status(s):
        apps.save_application(
            "default", cid, apps.Application(target=target, status=s, answers="Original answers")
        )

    brief = rewards.get_campaign("default", cid)
    set_status("applied")
    assert apps.list_apps("default", cid)["applications"][0]["answers"] == "Original answers"
    with pytest.raises(HTTPException, match="approval"):
        rewards.link_for_delivery(brief, "youtube", {"privacy": "public"}, "ex-one", target, [])
    set_status("approved")
    assert rewards.link_for_delivery(brief, "drive", {}, "ex-one", target, []) == ""
    with pytest.raises(HTTPException):
        apps.check(cid, "other:google:id")
    draft = Draft(
        ids=["one"],
        exports={"one": "ex-one"},
        assignments={"one": [target]},
        options={target: {"privacy": "public", "made_for_kids": False}},
        first=datetime.now(UTC).replace(tzinfo=None).isoformat(),
        timezone="UTC",
        immediate=True,
        reward_id=cid,
    )
    _, digest = deliveries.build_plan("default", draft)
    deliveries.schedule("default", deliveries.Schedule(draft=draft, digest=digest))
    set_status("declined")

    def unexpected(*args):
        raise AssertionError("An unapproved account reached delivery")

    monkeypatch.setattr(google, "deliver", unexpected)
    assert deliveries.run_one()
    row = rewards.list_posts("default")[0]
    assert row["status"] == "approval_hold" and not apps.deadlines("default")
    with pytest.raises(HTTPException):
        deliveries.release_approval_hold("default", row["id"])
    set_status("approved")
    assert deliveries.release_approval_hold("default", row["id"])["status"] == "queued"
    monkeypatch.setattr(
        google,
        "deliver",
        lambda *args: {"id": "abcdefghi01", "url": "https://youtu.be/abcdefghi01"},
    )
    assert deliveries.run_one()
    at = datetime.now(UTC) - timedelta(minutes=2)
    # Receiving an upload ID alone does not tell us precisely when the video was public.
    link = "https://youtu.be/abcdefghi01"
    apps.publication("default", row["id"], apps.Publication(url=link, at=at))
    clock = apps.deadlines("default")[0]
    assert (
        datetime.fromisoformat(clock["deadline"]) == at + timedelta(minutes=30)
        and clock["basis"] == "confirmed"
    )
    assert (
        rewards.list_posts("default")[0]["post_url"]
        == "https://www.youtube.com/watch?v=abcdefghi01"
    )
    rewards.submitted("default", row["id"], rewards.Submission(url=link))
    assert not apps.deadlines("default")
