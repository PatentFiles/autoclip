"""Regressions for real watermark rendering and version-specific cover selection."""

import subprocess
from io import BytesIO

import numpy as np
import pytest
from autoclip.api import batches, clips
from autoclip.api import media_art as artwork_api
from autoclip.config import ExportSettings
from autoclip.db import store
from autoclip.db.models import Clip, Export, Job, Source
from autoclip.pipeline import captions, export, ffmpeg, local_cover, media_art
from autoclip.pipeline.reframe.croppath import centre_crop
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from PIL import Image


@pytest.fixture
def solid_video(tmp_path):
    path = tmp_path / "input.mp4"
    subprocess.run(
        [
            ffmpeg.ffmpeg_path(),
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=192x320:r=12:d=1",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
    )
    return path


@pytest.mark.slow
def test_watermark_pixels_survive_render_and_intro(solid_video, tmp_path, monkeypatch):
    monkeypatch.setitem(export.RATIOS, "9:16", (180, 320))
    out = tmp_path / "master.mp4"
    text = "@Brit's: 100% [live]"
    req = export.ExportRequest(
        solid_video,
        out,
        0,
        1,
        centre_crop(192, 320, 1),
        [],
        captions.get_style("bold_pop"),
        watermark=text,
    )
    export.export_clip(
        req, work_dir=tmp_path / "work", settings=ExportSettings(prefer_hardware_encoder=False)
    )
    combined = tmp_path / "with-intro.mp4"
    batches.prepend(solid_video, out, combined, text)
    assert ffmpeg.probe(combined).duration_s == pytest.approx(2, abs=0.15)
    for path, frame in [(out, 0), (out, 10), (combined, 5), (combined, 52)]:
        pixels = np.asarray(media_art.read_frame(path, frame))
        assert pixels[:40].max() > 120
        assert pixels[80:].max() < 18


@pytest.mark.parametrize("missing_cascade_component", [None, "CascadeClassifier", "data"])
def test_cover_selection_and_watermark_snapshot(
    initialised_db, solid_video, monkeypatch, missing_cascade_component
):
    if missing_cascade_component:
        monkeypatch.delattr(media_art.cv2, missing_cascade_component, raising=False)
    source = store.create_source(Source(id="src", type="upload", path=str(solid_video)))
    store.create_job(Job(id="job", source_id=source.id))
    clip = Clip(id="clip", job_id="job", start_s=0, end_s=1)
    store.replace_clips("job", [clip])
    record = store.create_export(Export(id="exp", clip_id=clip.id, path=str(solid_video)))
    app = FastAPI()
    app.include_router(clips.router)
    client = TestClient(app)
    base = "/api/exports/exp"
    frames = client.post(base + "/cover-frames")
    assert frames.status_code == 200, frames.text
    assert len(frames.json()) == 1  # a uniformly black clip has one distinct scene
    n = frames.json()[0]["frame"]
    assert client.get(f"{base}/frames/{n}").headers["Content-Type"] == "image/jpeg"
    assert client.get(f"{base}/frames/12345").status_code == 422
    assert client.get(base + "/cover").status_code == 404
    plain = client.post(base + "/cover-preview", json={"frame": n}).json()["revision"]
    branded = client.post(
        base + "/cover-preview", json={"frame": n, "headline": "Live from Dayton"}
    ).json()["revision"]
    assert client.put(base + "/cover/" + plain).status_code == 409
    assert client.put(base + "/cover/" + branded).status_code == 200
    content = client.get(base + "/cover").content
    assert Image.open(BytesIO(content)).size == (192, 320)
    assert len(content) < 2_000_000
    assert artwork_api.selected_cover_path("exp").read_bytes() == content
    assert client.delete(base + "/cover").status_code == 204
    assert artwork_api.selected_cover_path("exp") is None
    res = client.patch("/api/clips/clip", json={"watermark": "  @Brand  "})
    assert res.status_code == 200 and res.json()["watermark"] == "@Brand"
    with pytest.raises(HTTPException) as error:
        artwork_api.require_current_watermark(record)
    assert error.value.status_code == 409


def test_ai_styling_graph_uses_the_selected_frame():
    graph = local_cover.workflow("artist.png", "studio.safetensors", "warm lighting")
    assert graph["2"]["inputs"]["image"] == "artist.png"
    assert graph["6"]["inputs"]["latent_image"] == ["3", 0]
    assert graph["8"]["class_type"] == "PreviewImage"
