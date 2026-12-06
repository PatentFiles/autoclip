"""Owner-validated music-video workflow through actual FastAPI + disposable PostgreSQL.

Audio/visual analysis and FFmpeg are real. Only external Supabase signed-URL
transport is replaced with local media paths so no paid provider is invoked.
"""

from __future__ import annotations

import math
import subprocess
import wave
from array import array
from pathlib import Path
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from cloud import gateway, store
from cloud.app import app


def media(tmp_path: Path):
    song = tmp_path / "finished-song.wav"
    with wave.open(str(song), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(8000)
        wav.writeframes(
            array(
                "h",
                [
                    int(
                        11000 * math.sin(2 * math.pi * 220 * i / 8000)
                        + (12000 if (i / 8000) % 0.5 < 0.03 else 0)
                    )
                    for i in range(8000 * 4)
                ],
            ).tobytes()
        )
    video = tmp_path / "performance.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=12",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=220:sample_rate=8000",
            "-t",
            "5",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(video),
        ],
        timeout=35,
        check=True,
    )
    return song, video


def install(pg, owner, song, video):
    project, track, camera = uuid4(), uuid4(), uuid4()
    spath = f"{owner}/uploads/{uuid4()}.wav"
    vpath = f"{owner}/uploads/{uuid4()}.mp4"
    with psycopg.connect(pg[0]) as admin:
        admin.execute(
            "insert into public.autoclip_projects(id,user_id,title,kind,status)"
            " values(%s,%s,'Music video integration','music','draft')",
            (project, owner),
        )
        for ident, path, kind, size, length, w, h in [
            (track, spath, "audio", song.stat().st_size, 4, 0, 0),
            (camera, vpath, "video", video.stat().st_size, 5, 160, 90),
        ]:
            admin.execute(
                "insert into storage.objects(bucket_id,name,metadata)"
                " values('autoclip-media',%s,%s)",
                (path, psycopg.types.json.Jsonb({"size": size})),
            )
            admin.execute(
                "insert into public.autoclip_project_recordings"
                "(id,user_id,project_id,name,storage_path,media_type,size_bytes,"
                "duration_seconds,width,height,audio_stream,role,audio_count)"
                " values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,0,'shared',1)",
                (ident, owner, project, Path(path).name, path, kind, size, length, w, h),
            )
    return project, track, camera, {spath: song, vpath: video}


def test_actual_beat_plan_revision_quotes_and_reservation(pg, tenants, monkeypatch, tmp_path):
    owner, foreign = tenants
    song, video = media(tmp_path)
    project, track, camera, paths = install(pg, owner, song, video)

    # These prices never touch external RunPod. Only a real benchmark and
    # configured endpoint could enable the actual company-funded render.
    monkeypatch.setenv("CREDITS_RUNPOD_MUSIC", "30")
    monkeypatch.setattr(gateway, "identity", lambda key: str(owner if key == "owner" else foreign))
    monkeypatch.setattr(gateway, "signed", lambda path, **kwargs: (str(paths[path]), "test-only"))
    with store.connection() as db:
        db.execute(
            "update public.autoclip_accounts set tier='pro',"
            "paid_until=now()+interval '30 days',credits_available=1000 "
            "where user_id=%s",
            (owner,),
        )
    client = TestClient(app)
    target = f"/v1/studio/projects/{project}/music"
    headers = {"Authorization": "Bearer owner"}
    steps = client.get("/v1/studio/music/styles", headers=headers)
    assert steps.status_code == 200
    assert len(steps.json()["styles"]) >= 12
    assert "8k" in {x["id"] for x in steps.json()["resolutions"]}
    created = client.post(
        target + "/plan",
        headers=headers,
        json={
            "song_id": str(track),
            "style": "cinematic",
            "look": "vibrant",
            "density": 1,
            "captions": True,
            "lyrics_lrc": "[00:00.20]Catch the rhythm\n[00:02.10]Stay on time",
            "roles": {str(camera): "performance"},
        },
    )
    assert created.status_code == 200, created.text
    timeline = created.json()["document"]
    assert timeline["version"] == 2
    assert timeline["song_id"] == str(track)
    assert timeline["shots"]
    assert len(timeline["captions"]) == 2
    assert timeline["shots"][0]["grade"]["look"] == "vibrant"
    assert created.json()["revision"] == 1

    conflict = client.post(
        target + "/plan",
        headers=headers,
        json={
            "song_id": str(track),
            "style": "drill",
            "look": "punch",
        },
    )
    assert conflict.status_code == 409
    foreign_view = client.get(target + "/timeline", headers={"Authorization": "Bearer foreign"})
    assert foreign_view.status_code in (402, 404)

    timeline["shots"][0]["grade"]["saturation"] = 1.12
    save = client.put(
        target + "/timeline", headers=headers, json={"revision": 1, "document": timeline}
    )
    assert save.status_code == 200, save.text
    assert save.json()["revision"] == 2
    assert (
        client.put(
            target + "/timeline",
            headers=headers,
            json={
                "revision": 1,
                "document": timeline,
            },
        ).status_code
        == 409
    )
    quoted = client.get(
        target + "/quote",
        headers=headers,
        params={
            "resolution": "1080p",
            "codec": "h264",
            "format": "mp4",
            "aspect": "16:9",
        },
    )
    assert quoted.status_code == 200, quoted.text
    assert quoted.json()["total"] == 36
    assert not quoted.json()["available"]
    assert (
        client.post(
            target + "/render",
            headers=headers,
            json={
                "revision": 2,
                "request_id": str(uuid4()),
                "max_credits": 36,
            },
        ).status_code
        == 503
    )
    with store.connection() as db:
        before = db.execute(
            "select credits_reserved from public.autoclip_accounts where user_id=%s",
            (owner,),
        ).fetchone()["credits_reserved"]
    assert before == 0

    monkeypatch.setenv("RUNPOD_MUSIC_ENDPOINT", "private-gpu")
    monkeypatch.setenv("RUNPOD_API_KEY", "synthetic-gpu-test-key")
    monkeypatch.setenv("COST_USD_MUSIC_1080P", "0.001")
    monkeypatch.setenv("TARGET_GROSS_MARGIN", "0.60")
    quote = client.get(
        target + "/quote",
        headers=headers,
        params={
            "resolution": "1080p",
            "codec": "h264",
            "format": "mp4",
            "aspect": "16:9",
        },
    ).json()
    assert quote["available"]
    data = {
        "revision": 2,
        "request_id": str(uuid4()),
        "max_credits": quote["total"],
        "resolution": "1080p",
        "codec": "h264",
        "format": "mp4",
        "aspect": "16:9",
    }
    rendered = client.post(target + "/render", headers=headers, json=data)
    assert rendered.status_code == 202, rendered.text
    job_id = rendered.json()["job_id"]
    replay = client.post(target + "/render", headers=headers, json=data)
    assert replay.status_code == 202
    assert replay.json()["job_id"] == job_id
    with store.connection() as db:
        job = db.execute(
            "select payload,reserved_credits,capability from public.autoclip_jobs where id=%s",
            (job_id,),
        ).fetchone()
        assert job["capability"] == "runpod-music"
        assert job["reserved_credits"] == quote["total"]
        assert len(job["payload"]["music"]["assets"]) == 2
        assert job["payload"]["music"]["revision"] == 2
        assert (
            db.execute(
                "select count(*) as n from public.autoclip_jobs "
                "where user_id=%s and capability='runpod-music'",
                (owner,),
            ).fetchone()["n"]
            == 1
        )
        assert (
            db.execute(
                "select credits_reserved from public.autoclip_accounts where user_id=%s",
                (owner,),
            ).fetchone()["credits_reserved"]
            == quote["total"]
        )

        # The same exact output credits must settle in the durable ledger,
        # including adaptive color and lyric costs, not only base minutes.
        worker_receipt = {
            "path": f"{owner}/outputs/{job_id}.mp4",
            "kind": "video",
            "source_seconds": 4.0,
            "duration": 4.0,
            "resolution": "1080p",
            "codec": "h264",
            "format": "mp4",
            "aspect": "16:9",
            "shots": len(job["payload"]["music"]["timeline"]["shots"]),
            "captions_status": "generated",
        }
        settled = store.settle(db, job_id, True, result=worker_receipt)
        assert settled["charged_credits"] == quote["total"]
        assert (
            db.execute(
                "select count(*) as n from public.autoclip_exports "
                "where user_id=%s and project_id=%s",
                (owner, project),
            ).fetchone()["n"]
            == 1
        )
        assert (
            db.execute(
                "select credits_reserved from public.autoclip_accounts where user_id=%s",
                (owner,),
            ).fetchone()["credits_reserved"]
            == 0
        )
        again = store.settle(db, job_id, True, result=worker_receipt)
        assert again["charged_credits"] == quote["total"]


def test_unconfigured_cost_guard_blocks_even_at_8k(monkeypatch):
    from cloud import music_video as mv

    quote = mv.render_estimate(179, "8k", captions=True, auto_grade=True, style="drill")
    assert quote["total"] > 3 * 240
    assert not mv.measured_margin_ok(
        "8k",
        quote,
        env={
            "RUNPOD_MUSIC_ENDPOINT": "private-gpu",
            "COST_USD_MUSIC_8K": "0.001",
            "TARGET_GROSS_MARGIN": "0.60",
        },
    )
    assert mv.measured_margin_ok(
        "8k",
        quote,
        env={
            "RUNPOD_MUSIC_ENDPOINT": "private-gpu",
            "COST_USD_MUSIC_8K": "0.001",
            "TARGET_GROSS_MARGIN": "0.60",
            "ENABLE_ULTRA_HIGH_RES_MUSIC": "1",
        },
    )
