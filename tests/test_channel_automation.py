"""Exercise channel browsing, ordered media imports and a restartable local vault."""

from __future__ import annotations

import subprocess
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from autoclip import config
from autoclip.api import channel_catalog as cat
from autoclip.api import channel_monitor as mon
from autoclip.api import studio
from autoclip.db import connection, store
from autoclip.db.models import Clip, Export, Job, Source
from autoclip.pipeline import ffmpeg, ingest
from fastapi import HTTPException

CHANNEL = "UC" + "A" * 22
VIDEO1 = "FirstVid001"
VIDEO2 = "SecondVid02"


@pytest.fixture
def profile(initialised_db):
    mon.init()
    pid = studio.active_profile()
    with connection() as db:
        db.execute(
            "INSERT INTO youtube_channels VALUES(?,?,?,?)",
            (pid, CHANNEL, "Studio", "UU" + "A" * 22),
        )
    return pid


def seed(pid, ids):
    with connection() as db:
        for i, vid in enumerate(ids):
            db.execute(
                "INSERT OR IGNORE INTO youtube_catalog VALUES(?,?,?,?,?)",
                (pid, vid, CHANNEL, vid, "2026-12-%02d" % (i + 1)),
            )
    mon.remember(
        pid,
        CHANNEL,
        [{"id": id_, "published": "2026-12-%02d" % (i + 1)} for i, id_ in enumerate(ids)],
    )


def test_lookup_and_paged_catalog_includes_alt_formats(profile, monkeypatch):
    def youtube(req):
        if req.url.path.endswith("channels"):
            assert req.url.params["forHandle"] == "@studio"
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": CHANNEL,
                            "snippet": {"title": "Studio"},
                            "contentDetails": {"relatedPlaylists": {"uploads": "UU" + "A" * 22}},
                        }
                    ]
                },
            )
        token = req.url.params.get("pageToken")
        vid = VIDEO2 if token else VIDEO1
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "contentDetails": {"videoId": vid},
                        "snippet": {
                            "title": "A Short" if token else "Long video",
                            "publishedAt": "2026-12-01",
                        },
                    }
                ],
                **({} if token else {"nextPageToken": "second"}),
            },
        )

    @contextmanager
    def fixture_client(_):
        with httpx.Client(transport=httpx.MockTransport(youtube)) as client:
            yield client

    monkeypatch.setattr(cat, "youtube_client", fixture_client)
    assert cat.lookup_channels(profile, "https://youtube.com/@studio/shorts")[0]["id"] == CHANNEL
    first = cat.list_videos(profile, CHANNEL)
    assert first["items"][0]["id"] == VIDEO1 and first["next_page_token"] == "api:second"
    second = cat.list_videos(profile, CHANNEL, first["next_page_token"])
    assert second["items"][0]["thumbnail"].endswith(VIDEO2 + "/mqdefault.jpg")
    assert second["next_page_token"] == ""
    with pytest.raises(HTTPException):
        cat.import_selection("different-profile", [VIDEO1])


def test_new_upload_baseline_restart_and_per_hour_quota(profile, monkeypatch):
    old = {"id": VIDEO1, "published": "2026-12-01"}
    new = {"id": VIDEO2, "published": "2026-12-02"}
    records = [old]
    monkeypatch.setattr(cat, "fetch_page", lambda *_: {"items": records, "next_page_token": ""})
    policy = mon.Policy(
        enabled=True, channels=[CHANNEL], history=False, cadence="hourly", source_limit=1
    )
    assert mon.discover(profile, policy) == ""
    assert mon.status(profile)["sources"] == 0
    records.insert(0, new)
    mon.discover(profile, policy)
    mon.discover(profile, policy)
    now = datetime(2026, 12, 5, 15, 0, tzinfo=UTC)
    item = mon.claim(profile, policy, now)
    assert item["video_id"] == VIDEO2
    mon.recover()
    assert mon.claim(profile, policy, now)["job_id"] == item["job_id"]
    seed(profile, [VIDEO1])
    assert mon.claim(profile, policy, now + timedelta(hours=1)) is None
    assert mon.claim(profile, policy, now + timedelta(days=1))["video_id"] == VIDEO1


def test_custom_clipping_and_dst_transition():
    phoenix = mon.Policy(timezone="America/Phoenix", clip_times=["15:00", "07:00"], cadence="times")
    assert mon.cadence_key(phoenix, datetime(2026, 12, 5, 13, 30, tzinfo=UTC)) == ("2026-12-05", "")
    assert mon.cadence_key(phoenix, datetime(2026, 12, 5, 14, 30, tzinfo=UTC)) == (
        "2026-12-05",
        "2026-12-05 07:00",
    )
    eastern = mon.Policy(timezone="America/New_York", release_times=["01:30", "02:30", "03:30"])
    slots = list(mon.release_slots(eastern, datetime(2026, 3, 8, 5, tzinfo=UTC)))
    assert [s[0].hour for s in slots] == [1, 3]
    repeat = list(mon.release_slots(eastern, datetime(2026, 11, 1, 4, tzinfo=UTC)))
    assert len([s for s in repeat if s[0].hour == 1]) == 1


def create_stock(pid, tmp):
    seed(pid, [VIDEO1])
    with connection() as db:
        jid = db.execute(
            "SELECT job_id FROM youtube_candidates WHERE profile_id=?", (pid,)
        ).fetchone()[0]
    src = store.create_source(Source("source", "upload", str(tmp / "original.mp4"), "Original"))
    store.create_job(Job(jid, src.id, status="done"))
    clips = [
        Clip("clip-a", jid, 0, 4, rank=1, title="A"),
        Clip("clip-b", jid, 5, 9, rank=2, title="B"),
    ]
    store.replace_clips(jid, clips)
    for c in clips:
        path = tmp / (c.id + ".mp4")
        path.write_bytes(b"local export")
        store.create_export(Export("export-" + c.id, c.id, str(path)))
    return clips


def test_real_outbox_honors_opt_in_capacity_and_restart(profile, tmp_path, monkeypatch):
    create_stock(profile, tmp_path)
    key = profile + ":google:test"
    dest = {
        "platform": "youtube",
        "external": "test",
        "id": "test",
        "key": key,
        "label": "test",
        "profile_id": profile,
        "connector": "google",
    }
    monkeypatch.setattr(studio, "destinations", lambda p: [dest])
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    opts = {key: {"privacy": "private", "made_for_kids": False}}
    policy = mon.Policy(
        channels=[CHANNEL],
        enabled=True,
        timezone="UTC",
        release_times=[(now + timedelta(minutes=m)).strftime("%H:%M") for m in [20, 40]],
        destinations=[key],
        options=opts,
    )
    mon.plan_releases(profile, policy, now)
    assert mon.vault(profile)[1] == 2
    policy.publish = True
    mon.plan_releases(profile, policy, now)
    assert mon.vault(profile) == ([], 2)
    # Simulate an interruption between the delivery transaction and local reservation update.
    with connection() as db:
        db.execute("UPDATE youtube_slots SET state='pending'")
    mon.plan_releases(profile, policy, now)
    with connection() as db:
        rows = db.execute("SELECT export_id,due FROM studio_deliveries ORDER BY due").fetchall()
        assert [r["export_id"] for r in rows] == ["export-clip-a", "export-clip-b"]
        db.execute("UPDATE studio_deliveries SET status='sent' WHERE export_id='export-clip-a'")
    assert mon.vault(profile)[1] == 1


def test_blocked_release_is_recoverable_without_draining_vault(profile, tmp_path, monkeypatch):
    create_stock(profile, tmp_path)
    key = profile + ":google:test"
    monkeypatch.setattr(studio, "destinations", lambda p: [])
    now = datetime.now(UTC)
    policy = mon.Policy(
        channels=[CHANNEL],
        enabled=True,
        publish=True,
        timezone="UTC",
        release_times=[(now + timedelta(minutes=m)).strftime("%H:%M") for m in [20, 40]],
        destinations=[key],
    )
    for _ in range(3):
        mon.plan_releases(profile, policy, now)
    releases = mon.status(profile)["releases"]
    assert len(releases) == 1 and releases[0]["state"] == "blocked"
    mon.replan(profile)
    assert mon.status(profile)["available"] == 2


@pytest.mark.asyncio
async def test_preflight_and_vault_boundary(profile, tmp_path, monkeypatch):
    from autoclip.providers import readiness

    seed(profile, [VIDEO1])
    policy = mon.Policy(enabled=True, channels=[CHANNEL], vault_target=1, clips_per_source=5)
    mon.save_policy(profile, policy)
    fake = AsyncMock(side_effect=RuntimeError("Missing provider"))
    monkeypatch.setattr(readiness, "ensure_highlight_provider", fake)
    monkeypatch.setattr(
        mon, "source_for", lambda *args: pytest.fail("preflight precedes ingestion")
    )
    with pytest.raises(RuntimeError, match="Missing provider"):
        await mon.produce(profile, policy, datetime.now(UTC), 1)
    assert mon.status(profile)["sources"] == 1
    fake.side_effect = None
    source = store.create_source(
        Source("source", "upload", str(tmp_path / "original.mp4"), "Original")
    )
    monkeypatch.setattr(mon, "source_for", lambda *_: source)
    await mon.produce(profile, policy, datetime.now(UTC), 1)
    jobs = store.list_jobs()
    assert len(jobs) == 1 and jobs[0].provider == config.load().active_provider
    assert jobs[0].settings["clips"]["max_clips"] == 1


def test_real_ffmpeg_ordered_mashup_and_provenance(profile, tmp_path, monkeypatch):
    seed(profile, [VIDEO1, VIDEO2])
    colors = {VIDEO1: "red", VIDEO2: "blue"}
    for vid, color in colors.items():
        args = [
            ffmpeg.ffmpeg_path(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=" + color + ":s=96x64:r=20",
        ]
        if vid == VIDEO2:
            args += ["-f", "lavfi", "-i", "sine=frequency=300"]
        subprocess.run(
            [
                *args,
                "-t",
                "0.6",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(tmp_path / (vid + ".mp4")),
            ],
            check=True,
            capture_output=True,
        )

    def fake_download(url, settings, *, allow_silent_video):
        vid = url.split("=")[-1]
        path = tmp_path / (vid + ".mp4")
        info = ingest._probe_and_validate(path, allow_silent_video=allow_silent_video)
        return Source(
            vid,
            "youtube",
            str(path),
            width=info.width,
            height=info.height,
            duration_s=info.duration_s,
            has_audio=info.has_audio,
        )

    monkeypatch.setattr(ingest, "ingest_youtube", fake_download)
    merged = cat.import_selection(profile, [VIDEO2, VIDEO1], "Ordered reel")
    assert merged.title == "Ordered reel" and merged.has_audio and merged.duration_s >= 1.15
    colors = []
    for stamp in ("0.15", "0.95"):
        rgb = subprocess.check_output(
            [
                ffmpeg.ffmpeg_path(),
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                stamp,
                "-i",
                merged.path,
                "-frames:v",
                "1",
                "-vf",
                "scale=1:1",
                "-pix_fmt",
                "rgb24",
                "-f",
                "rawvideo",
                "-",
            ]
        )
        colors.append(rgb)
    assert colors[0][2] > colors[0][0] and colors[1][0] > colors[1][2]
    with connection() as db:
        assert [
            r[0]
            for r in db.execute(
                "SELECT video_id FROM youtube_source_items WHERE source_id=? ORDER BY position",
                (merged.id,),
            )
        ] == [VIDEO2, VIDEO1]
    assert Path(store.get_source(merged.id).path).is_file()
