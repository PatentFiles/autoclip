from __future__ import annotations

import subprocess
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import opentimelineio as otio
import pytest
from autoclip.api import podcast_brand, podcasts, studio
from autoclip.db import store
from autoclip.pipeline import podcast
from autoclip.pipeline.ffmpeg import ffmpeg_path
from fastapi import FastAPI
from fastapi.testclient import TestClient


def tone(path, freq, seconds, *, gated=False):
    rate = 48000
    t = np.arange(int(seconds * rate)) / rate
    signal = 0.65 * np.sin(2 * np.pi * freq * t)
    if gated:
        signal *= (t > 1.3) & (t < 2.8)
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, rate, 0, "NONE", ""))
        out.writeframes((signal * 32767).astype("<i2").tobytes())


def audio_level(path, start, end, freq):
    data = subprocess.check_output(
        [
            ffmpeg_path(),
            "-loglevel",
            "error",
            "-ss",
            str(start),
            "-i",
            str(path),
            "-t",
            str(end - start),
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-ar",
            "48000",
            "-f",
            "f32le",
            "-",
        ]
    )
    x = np.frombuffer(data, np.float32)
    basis = np.exp(-2j * np.pi * freq * np.arange(len(x)) / 48000)
    return abs(np.sum(x * basis)) * 2 / len(x)


def test_profile_library_ducked_master_and_clean_shorts(initialised_db, tmp_path, monkeypatch):
    app = FastAPI()
    for router in (studio.router, podcast_brand.router, podcasts.router):
        app.include_router(router)
    monkeypatch.setattr(podcasts._pool, "submit", lambda fn, *args: fn(*args))
    with TestClient(app) as c:
        pid = c.post("/api/studio/profiles", json={"name": "Producer"}).json()["id"]
        other = c.post("/api/studio/profiles", json={"name": "Guest"}).json()["id"]
        base = f"/api/studio/profiles/{pid}"
        library = base + "/production"
        guest = f"/api/studio/profiles/{other}/production"

        def add(kind, name, shared=False):
            response = c.post(
                library + "/assets",
                data={"kind": kind, "shared": str(shared).lower()},
                files={"file": (name, (tmp_path / name).read_bytes())},
            )
            assert response.status_code == 201, response.text
            return response.json()["id"]

        tone(tmp_path / "Dialogue.wav", 330, 4, gated=True)
        tone(tmp_path / "Theme.wav", 1230, 0.8)
        tone(tmp_path / "Jingle.wav", 700, 1)
        subprocess.run(
            [
                ffmpeg_path(),
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=red:size=96x64:rate=30",
                "-t",
                "0.5",
                "-c:v",
                "libx264",
                str(tmp_path / "Outro.mp4"),
            ],
            check=True,
        )
        bed, intro, outro = (
            add("music", "Theme.wav", True),
            add("intro", "Jingle.wav"),
            add("outro", "Outro.mp4"),
        )
        assert c.get(guest + "/assets/" + bed).status_code == 200
        assert c.get(guest + "/assets/" + intro).status_code == 404
        plan = {
            "episode": {"intro": intro, "outro": outro, "music": bed, "gain_db": -20},
            "clips": True,
        }
        assert c.put(library + "/defaults", json=plan).status_code == 200
        assert c.put(guest + "/defaults", json=plan).status_code == 404
        assert c.get(library).json()["defaults"] == plan
        ep = base + "/podcasts/" + c.post(base + "/podcasts", json={"title": "Talk"}).json()["id"]
        row = c.post(
            ep + "/tracks",
            files={"file": ("Dialogue.wav", (tmp_path / "Dialogue.wav").read_bytes())},
        ).json()
        tid = row["tracks"][0]["id"]
        cfg = {
            "title": "Talk",
            "main": tid,
            "tracks": [{"id": tid, "role": "shared", "offset": 0}],
            "remove_silence": False,
        }
        assert c.post(ep + "/render", json=cfg).status_code == 202
        finished = c.get(ep).json()
        assert finished["status"] == "done", finished["error"]
        result = finished["result"]
        assert result["intro_duration"] == 1 and result["outro_duration"] == 0.5
        assert result["duration"] == pytest.approx(5.5, abs=0.04)
        clean = Path(store.get_source(result["source_id"]).path)
        assert podcast.media(clean)["duration"] == pytest.approx(4, abs=0.04)
        output = tmp_path / "finished.m4a"
        output.write_bytes(c.get(ep + "/files/video").content)
        assert podcast.media(output)["duration"] == pytest.approx(5.5, abs=0.04)
        assert audio_level(output, 0.2, 0.7, 700) > 0.3
        assert audio_level(output, 2.7, 3.3, 330) > 0.3
        # The same looping bed is audibly ducked when the voice is present.
        quiet = audio_level(output, 1.50, 2.0, 1230)
        assert 0.005 < quiet < 0.13
        assert audio_level(output, 2.7, 3.3, 1230) < 0.44 * quiet
        assert audio_level(clean, 0.4, 0.8, 1230) < 0.001
        ot = c.get(ep + "/files/timeline")
        timeline = otio.adapters.read_from_string(ot.text, adapter_name="otio_json")
        assert timeline.duration().to_seconds() == pytest.approx(5.5)
        assert timeline.tracks[-1].name == "Finished episode mix"

        # Vertical master uses audio-only intro over a held video frame and the
        # independently uploaded video outro (with silence if it has no audio).
        sample = tmp_path / "short.mp4"
        subprocess.run(
            [
                ffmpeg_path(),
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=blue:size=96x160:rate=30",
                "-i",
                str(tmp_path / "Dialogue.wav"),
                "-t",
                "2",
                "-c:v",
                "libx264",
                "-c:a",
                "aac",
                str(sample),
            ],
            check=True,
        )
        export = SimpleNamespace(id="short", path=str(sample), base_export_id=None)
        scheduled = podcast_brand.clip_settings(pid)
        branded = podcast_brand.branded_export(export, pid=pid, plan=scheduled)
        assert podcast.media(branded)["duration"] == pytest.approx(3.5, abs=0.05)
        timestamp = branded.stat().st_mtime_ns
        assert (
            podcast_brand.branded_export(export, pid=pid, plan=scheduled).stat().st_mtime_ns
            == timestamp
        )
        assert podcast_brand.clip_settings(pid, own_intro=True) == {"outro": outro}
        # The actual single download, batch and queue consume the same cached bytes.
        from datetime import UTC, datetime, timedelta
        from io import BytesIO
        from zipfile import ZipFile

        from autoclip.api import batches, clips, deliveries, google, publishing
        from autoclip.db.models import Clip, Export, Job

        for router in (batches.router, clips.router, deliveries.router):
            app.include_router(router)
        studio.activate(pid)
        store.create_job(Job("shortjob", result["source_id"], status="done"))
        store.replace_clips(
            "shortjob", [Clip("highlight", "shortjob", 0, 2, title="Episode moment")]
        )
        record = Export("short", "highlight", str(sample))
        store.create_export(record)
        single = c.get("/api/exports/short/download")
        assert single.status_code == 200 and single.content == branded.read_bytes()
        batch = c.post("/api/batch-export", data={"export_ids": '["short"]'})
        assert batch.status_code == 200, batch.text[:400]
        with ZipFile(BytesIO(batch.content)) as archive:
            file = tmp_path / "batched.mp4"
            file.write_bytes(archive.read(archive.namelist()[0]))
            assert podcast.media(file)["duration"] == pytest.approx(3.5, abs=0.05)
        key = pid + ":google:fixture"
        monkeypatch.setattr(
            studio,
            "destinations",
            lambda pid: [
                {
                    "key": pid + ":google:fixture",
                    "profile_id": pid,
                    "connector": "google",
                    "id": "fixture-" + pid,
                    "platform": "drive",
                    "label": "Local test drive",
                }
            ],
        )
        checked = []

        def receive(pid, channel, media, metadata, cover):
            checked.append(Path(media).read_bytes())
            return {"id": "fixture", "url": ""}

        monkeypatch.setattr(google, "deliver", receive)
        start = (datetime.now(UTC) - timedelta(seconds=5)).replace(tzinfo=None).isoformat()
        draft = publishing.Draft(
            ids=["highlight"],
            exports={"highlight": "short"},
            assignments={"highlight": [key]},
            first=start,
            timezone="UTC",
        )
        collab = draft.model_copy(
            update={
                "collaborators": [other],
                "assignments": {"highlight": [key, other + ":google:fixture"]},
            }
        )
        rows = deliveries.preview(pid, collab)["deliveries"]
        assert {r["destination_profile"]: r["channel_idents"] for r in rows} == {
            pid: scheduled,
            other: {},
        }
        preview = deliveries.preview(pid, draft)
        assert preview["deliveries"][0]["channel_idents"] == scheduled
        deliveries.schedule(pid, deliveries.Schedule(draft=draft, digest=preview["digest"]))
        assert c.put(library + "/defaults", json={}).status_code == 200
        assert deliveries.run_one()
        assert checked == [branded.read_bytes()]
        assert podcast_brand.branded_export(export, pid=pid) == sample
        assert podcast_brand.branded_export(export, pid=pid, plan=scheduled) == branded
