"""Music-video source-quality and subscription protection regressions.

No invented production provider costs. Tests use real source durations,
isolated PostgreSQL, and editable timeline state from the actual API.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from cloud import gateway, music_video, pricing, store
from cloud.app import app


def stats():
    return {
        "brightness": 0.42,
        "contrast": 0.43,
        "saturation": 0.31,
        "highlights": 0.01,
        "shadows": 0.02,
        "motion": 0.3,
    }


def test_short_broll_is_not_rejected_when_usable_performance_exists():
    song, performance, broll = uuid4(), uuid4(), uuid4()
    videos = [
        {"id": str(performance), "duration_seconds": 15, "role": "performance", "stats": stats()},
        {"id": str(broll), "duration_seconds": 1.1, "role": "broll", "stats": stats()},
    ]
    timeline = music_video.make_timeline(
        str(song),
        videos,
        12,
        {"beat_times": [], "energy": [0.1] * 12},
        "cinematic",
        "vibrant",
    )
    assert timeline["duration"] == 12
    assert timeline["shots"]
    assert all(
        shot["source_id"] != str(broll) or shot["end"] - shot["start"] <= 1.2
        for shot in timeline["shots"]
    )
    assert timeline["shots"][-1]["end"] == 12
    with pytest.raises(ValueError, match="No source take"):
        music_video.make_timeline(
            str(song),
            [{**videos[0], "duration_seconds": 0.9}],
            12,
            {"beat_times": [], "energy": []},
            "cinematic",
            "natural",
        )


def test_ass_lyrics_keep_punctuation_without_override_injection(tmp_path):
    song = music_video.read_lrc(
        "[00:00.20]Sunny skies, LA, palm trees\n[00:02.20]Keep moving {\\b1} forward",
        5,
    )
    target = tmp_path / "lyrics.ass"
    music_video.captions_ass(song, target)
    text = target.read_text(encoding="utf8")
    assert "Sunny skies, LA, palm trees" in text
    assert "�" not in text
    assert "{\\b1}" not in text
    assert "Keep moving (b1) forward" in text
    assert len(text.split("Dialogue:")) - 1 == 2


def test_cost_reserve_rejects_optimistic_underpricing():
    floor = pricing.floor_net_revenue_per_credit()
    safer = pricing.conservative_net_credit_after_reserves()
    assert Decimal(0) < safer < floor
    assert float(safer) < 0.03
    assert (
        pricing.conservative_net_credit_after_reserves(
            egress_gib_per_storage_gib=0,
            monthly_infrastructure_fraction=0,
        )
        > safer
    )
    with pytest.raises(ValueError):
        pricing.conservative_net_credit_after_reserves(
            monthly_infrastructure_fraction=Decimal("1.0")
        )


def test_music_video_cost_gate_requires_actual_worker_benchmark(monkeypatch):
    from cloud import music_video_api as api

    quote = music_video.render_estimate(180, "4k", captions=True, auto_grade=True, style="drill")
    monkeypatch.setenv("AUTOCLIP_EDITING_BACKEND", "runpod")
    monkeypatch.setenv("RUNPOD_API_KEY", "private-qa")
    monkeypatch.setenv("RUNPOD_MUSIC_ENDPOINT", "private-music-worker")
    monkeypatch.setenv("TARGET_GROSS_MARGIN", "0.6")
    monkeypatch.delenv("COST_USD_MUSIC_4K", raising=False)
    assert api._enabled("4k", quote) is False
    monkeypatch.setenv("COST_USD_MUSIC_4K", "100")
    assert api._enabled("4k", quote) is False
    monkeypatch.setenv("COST_USD_MUSIC_4K", "0.001")
    assert api._enabled("4k", quote) is True
    assert (
        api._enabled(
            "8k",
            music_video.render_estimate(180, "8k", captions=True, auto_grade=True, style="drill"),
        )
        is False
    )


def test_analyzer_does_not_save_fake_grades_for_unreadable_footage(
    pg,
    tenants,
    monkeypatch,
):
    owner = tenants[0]
    project, song, take = uuid4(), uuid4(), uuid4()
    with psycopg.connect(pg[0]) as admin:
        admin.execute(
            "insert into public.autoclip_projects "
            "(id,user_id,title,kind,status) "
            "values(%s,%s,'Unmeasurable footage','music','draft')",
            (project, owner),
        )
        for ident, media, extension, length, width, height in [
            (song, "audio", ".wav", 4, 0, 0),
            (take, "video", ".mp4", 5, 1920, 1080),
        ]:
            path = f"{owner}/uploads/{uuid4()}{extension}"
            admin.execute(
                "insert into public.autoclip_project_recordings"
                "(id,user_id,project_id,name,storage_path,media_type,size_bytes,"
                "duration_seconds,width,height,audio_stream,role,audio_count)"
                " values(%s,%s,%s,'Recorded clip',%s,%s,5000,%s,%s,%s,0,'shared',1)",
                (ident, owner, project, path, media, length, width, height),
            )
    monkeypatch.setattr(gateway, "identity", lambda _: str(owner))
    monkeypatch.setattr(gateway, "signed", lambda path, **_: (path, "test-only"))
    monkeypatch.setattr(music_video, "audio_samples", lambda *_: [0.1] * 32000)
    monkeypatch.setattr(music_video, "analyze_beat", lambda *_: {"beat_times": [], "energy": []})
    monkeypatch.setattr(
        music_video,
        "sample_video",
        lambda *_args, **_kwargs: {**stats(), "unmeasured": True},
    )
    with store.connection() as db:
        db.execute(
            "update public.autoclip_accounts set tier='pro',"
            "paid_until=now()+interval '30 days' where user_id=%s",
            (owner,),
        )
    response = TestClient(app).post(
        f"/v1/studio/projects/{project}/music/plan",
        headers={"Authorization": "Bearer owner"},
        json={"song_id": str(song), "style": "cinematic", "look": "vibrant"},
    )
    assert response.status_code == 422, response.text
    assert "visually analyzed" in response.text
    with store.connection() as db:
        assert (
            db.execute(
                "select count(*) as n from public.autoclip_project_timelines where project_id=%s",
                (project,),
            ).fetchone()["n"]
            == 0
        )


def test_sync_confidence_is_not_enough_when_timing_falls_outside_source():
    master, camera, broll = uuid4(), uuid4(), uuid4()
    take = {
        "id": str(camera),
        "duration_seconds": 4,
        "role": "performance",
        "sync_offset": 2.5,
        "sync_confidence": 0.92,
        "stats": stats(),
    }
    other = {
        "id": str(broll),
        "duration_seconds": 10,
        "role": "broll",
        "stats": stats(),
    }
    timeline = music_video.make_timeline(
        str(master),
        [take, other],
        6,
        {"beat_times": [], "energy": []},
        "performance",
        "natural",
    )
    for shot in timeline["shots"]:
        if shot["source_id"] == str(camera) and shot["sync"] == "matched":
            exact = shot["start"] - take["sync_offset"]
            assert exact >= 0
            assert abs(shot["source_start"] - exact) < 0.05
            assert exact + shot["end"] - shot["start"] <= take["duration_seconds"] + 0.06
    # Source begins 2.5 seconds into the master, so opening shot is not a
    # falsely labeled synchronized performance shot.
    assert timeline["shots"][0]["sync"] != "matched"
